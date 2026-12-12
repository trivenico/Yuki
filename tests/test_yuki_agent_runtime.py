import tempfile
import unittest
from pathlib import Path

from yuki_agent_runtime import TaskStore
from core.tool_execution_ledger import SQLiteToolExecutionLedger


class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite3")

    def tearDown(self):
        # Close every connection before deleting the temporary directory; Windows
        # does not permit removal of an open SQLite database file.
        with self.store._session():
            pass
        self.temp.cleanup()

    def test_approval_is_required_by_default(self):
        task = self.store.submit("coding", {"goal": "review tests"})
        self.assertEqual(task["status"], "queued")
        self.assertTrue(task["approval_required"])
        self.assertIsNone(self.store.claim_next("worker-a"))
        approved = self.store.approve(task["id"], approved_by="owner")
        self.assertTrue(approved["approved"])
        claimed = self.store.claim_next("worker-a")
        self.assertEqual(claimed["id"], task["id"])
        self.assertEqual(claimed["status"], "running")
        self.assertEqual(claimed["attempts"], 1)

    def test_no_approval_needed_when_explicitly_disabled(self):
        task = self.store.submit("read-only", {}, approval_required=False)
        self.assertIsNotNone(self.store.claim_next("worker"))
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_idempotency_key_prevents_duplicate_tasks(self):
        first = self.store.submit("research", {"q": "models"}, idempotency_key="research-1")
        second = self.store.submit("research", {"q": "different"}, idempotency_key="research-1")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.store.list_tasks()), 1)

    def test_durable_event_rejects_oversized_or_non_json_details(self):
        task = self.store.submit("test", {}, approval_required=False)
        invalid_details = [
            {"value": "x" * 4097},
            {"value": float("nan")},
            {"value": "\ud800"},
        ]
        for details in invalid_details:
            with self.subTest(details_type=type(details["value"]).__name__):
                with self.store._session() as db:
                    db.execute("BEGIN IMMEDIATE")
                    with self.assertRaisesRegex(ValueError, "event details"):
                        self.store._event(db, task["id"], "invalid_event", details)
                    db.rollback()
        events = self.store.events(task["id"])
        self.assertEqual([event["event"] for event in events], ["submitted"])

    def test_task_event_anchor_receipt_is_persisted_with_compare_and_swap(self):
        import hashlib

        task = self.store.submit(
            "anchor-receipt", {"scope": "receipt"}, approval_required=False,
        )
        pending = self.store.pending_task_event_anchors(limit=10)
        self.assertEqual(len(pending), 1)
        item = pending[0]
        receipt = {
            "object_key": "yuki/task-events/test/1.json",
            "version_id": "immutable-version-1",
            "content_sha256": hashlib.sha256(b"signed-checkpoint").hexdigest(),
            "key_id": "test-public-key",
            "signature": "base64-signature",
            "retention_until": "2030-01-01T00:00:00+00:00",
            "archived_at": "2029-01-01T00:00:00+00:00",
        }
        archived = self.store.mark_task_event_anchor_archived(
            event_sequence=item["event_sequence"],
            expected_event_hash=item["event_hash"],
            receipt=receipt,
        )
        self.assertEqual(archived["status"], "archived")
        self.assertEqual(
            self.store.task_event_anchor_status(task_id=task["id"])["counts"],
            {"pending": 0, "blocked_legacy": 0, "archived": 1},
        )
        # Reconciliation is idempotent only for the exact same receipt.
        self.store.mark_task_event_anchor_archived(
            event_sequence=item["event_sequence"],
            expected_event_hash=item["event_hash"],
            receipt=receipt,
        )
        conflicting = dict(receipt, version_id="different-version")
        with self.assertRaisesRegex(ValueError, "receipt_conflict"):
            self.store.mark_task_event_anchor_archived(
                event_sequence=item["event_sequence"],
                expected_event_hash=item["event_hash"],
                receipt=conflicting,
            )

    def test_task_event_anchor_receipt_rejects_stale_event_hash(self):
        task = self.store.submit(
            "anchor-stale-receipt", {}, approval_required=False,
        )
        item = self.store.pending_task_event_anchors(limit=1)[0]
        receipt = {
            "object_key": "yuki/task-events/test/2.json",
            "version_id": "immutable-version-2",
            "content_sha256": "a" * 64,
            "key_id": "test-public-key",
            "signature": "base64-signature",
            "retention_until": "2030-01-01T00:00:00+00:00",
            "archived_at": "2029-01-01T00:00:00+00:00",
        }
        with self.assertRaisesRegex(ValueError, "anchor_hash_conflict"):
            self.store.mark_task_event_anchor_archived(
                event_sequence=item["event_sequence"],
                expected_event_hash="f" * 64,
                receipt=receipt,
            )
        self.assertEqual(
            self.store.task_event_anchor_status(task_id=task["id"])["counts"]["pending"],
            1,
        )

    def test_task_event_anchor_outbox_is_atomic_with_verified_event_append(self):
        task = self.store.submit(
            "anchor-outbox", {"scope": "atomic"}, approval_required=False,
        )
        with self.store._session() as db:
            row = db.execute(
                "SELECT event_sequence,task_id,chain_version,previous_hash,event_hash,status "
                "FROM agent_task_event_anchor_outbox WHERE task_id=?",
                (task["id"],),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["task_id"], task["id"])
        self.assertEqual(row["chain_version"], 1)
        self.assertEqual(row["previous_hash"], "0" * 64)
        self.assertEqual(len(row["event_hash"]), 64)
        self.assertEqual(row["status"], "pending")

        with self.store._session() as db:
            db.execute("BEGIN IMMEDIATE")
            self.store._event(db, task["id"], "rolled_back_anchor_event", {})
            db.rollback()
        with self.store._session() as db:
            event = db.execute(
                "SELECT 1 FROM agent_task_events WHERE task_id=? AND event=?",
                (task["id"], "rolled_back_anchor_event"),
            ).fetchone()
            outbox = db.execute(
                "SELECT 1 FROM agent_task_event_anchor_outbox "
                "WHERE task_id=? AND status='pending' ORDER BY event_sequence DESC LIMIT 1",
                (task["id"],),
            ).fetchone()
        self.assertIsNone(event)
        self.assertEqual(outbox["event_sequence"], row["event_sequence"])

    def test_task_event_hash_chain_detects_historical_mutation(self):
        task = self.store.submit("integrity", {"scope": "task-events"}, approval_required=False)
        status = self.store.event_chain_status(task["id"])
        self.assertTrue(status["valid"])
        self.assertEqual(status["integrity_status"], "verified")
        events = self.store.events(task["id"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["chain_version"], 1)
        self.assertEqual(events[0]["previous_hash"], "0" * 64)
        self.assertEqual(len(events[0]["event_hash"]), 64)

        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET details_json=? WHERE task_id=?",
                ('{"scope":"rewritten"}', task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.events(task["id"])

    def test_legacy_task_event_chain_is_explicitly_unverified_after_migration(self):
        task = self.store.submit("legacy", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "DELETE FROM agent_task_event_chain_state WHERE task_id=?",
                (task["id"],),
            )
            db.execute(
                "UPDATE agent_task_events SET chain_version=NULL,previous_hash=NULL,event_hash=NULL "
                "WHERE task_id=?", (task["id"],),
            )
        reopened = TaskStore(self.store.database)
        status = reopened.event_chain_status(task["id"])
        self.assertTrue(status["valid"])
        self.assertEqual(status["integrity_status"], "legacy_unverified")
        self.assertEqual(status["event_count"], 1)
        with reopened._session() as db:
            row = db.execute(
                "SELECT status FROM agent_task_event_anchor_outbox "
                "WHERE task_id=? ORDER BY event_sequence LIMIT 1",
                (task["id"],),
            ).fetchone()
        self.assertEqual(row["status"], "blocked_legacy")
        with reopened._session() as db:
            db.execute("BEGIN IMMEDIATE")
            reopened._event(db, task["id"], "post_migration_event", {"safe": True})
        status_after_append = reopened.event_chain_status(task["id"])
        self.assertEqual(status_after_append["integrity_status"], "legacy_unverified")
        self.assertEqual(status_after_append["event_count"], 2)
        with reopened._session() as db:
            row = db.execute(
                "SELECT status FROM agent_task_event_anchor_outbox "
                "WHERE task_id=? ORDER BY event_sequence DESC LIMIT 1",
                (task["id"],),
            ).fetchone()
        self.assertEqual(row["status"], "blocked_legacy")

    def test_task_lifecycle_refuses_corrupted_event_history(self):
        task = self.store.submit("integrity", {}, approval_required=False)
        claimed = self.store.claim_next("integrity-worker")
        self.assertEqual(claimed["id"], task["id"])
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET details_json=? WHERE task_id=? AND event='claimed'",
                ('{"worker_id":"forged"}', task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.heartbeat(task["id"], "integrity-worker")
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_cancellation_refuses_corrupted_event_history(self):
        task = self.store.submit("integrity", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=?",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.cancel(task["id"], requested_by="operator")
        self.assertEqual(self.store.get(task["id"])["status"], "queued")

    def test_owner_approval_refuses_corrupted_event_history(self):
        task = self.store.submit(
            "owner-approval", {}, owner_id="owner", session_id="session",
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET details_json=? WHERE task_id=?",
                ('{"forged":true}', task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.approve_owner_task(
                task["id"], owner_id="owner", session_id="session",
            )
        self.assertFalse(self.store.get(task["id"])["approved"])

    def test_tool_approval_request_refuses_corrupted_event_history(self):
        task = self.store.submit(
            "tool-approval", {}, approval_required=False,
            owner_id="owner", session_id="session",
        )
        self.store.claim_next("worker-a")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=? AND event='claimed'",
                (task["id"],),
            )
        action = {
            "kind": "structured_tool_call", "tool_name": "calendar.create",
            "call_id": "integrity-call", "arguments": {"title": "Review"},
        }
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.request_tool_approval(
                task["id"], "worker-a", action,
                owner_id="owner", session_id="session",
            )
        self.assertFalse(self.store.get(task["id"])["awaiting_tool_approval"])

    def test_approved_tool_action_claim_refuses_corrupted_event_history(self):
        task = self.store.submit(
            "tool-approval", {}, approval_required=False,
            owner_id="owner", session_id="session",
        )
        self.store.claim_next("worker-a")
        action = {
            "kind": "structured_tool_call", "tool_name": "calendar.create",
            "call_id": "integrity-claim", "arguments": {"title": "Review"},
        }
        pending = self.store.request_tool_approval(
            task["id"], "worker-a", action,
            owner_id="owner", session_id="session",
        )
        self.store.approve_tool_action(
            task["id"], owner_id="owner", session_id="session",
            action_digest=pending["action_digest"], approved_by="owner",
        )
        self.store.claim_next("worker-b")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=? AND event='claimed'",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.get_approved_tool_action(task["id"], "worker-b")
        self.assertIsNone(self.store.tool_action_recovery_metadata(task["id"])["claimed_at"])

    def test_tool_action_approval_refuses_corrupted_event_history(self):
        task = self.store.submit(
            "tool-approval", {}, approval_required=False,
            owner_id="owner", session_id="session",
        )
        self.store.claim_next("worker-a")
        action = {
            "kind": "structured_tool_call", "tool_name": "calendar.create",
            "call_id": "integrity-approval", "arguments": {"title": "Review"},
        }
        pending = self.store.request_tool_approval(
            task["id"], "worker-a", action,
            owner_id="owner", session_id="session",
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET details_json=? WHERE task_id=? AND event='tool_approval_requested'",
                ('{"forged":true}', task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.approve_tool_action(
                task["id"], owner_id="owner", session_id="session",
                action_digest=pending["action_digest"], approved_by="owner",
            )
        self.assertEqual(self.store.tool_action_recovery_metadata(task["id"])["status"], "pending")

    def test_task_plan_step_commit_refuses_corrupted_event_history(self):
        task = self.store.submit("agent", {"task_plan": {
            "schema_version": 1, "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
            ],
        }}, approval_required=False)
        self.store.claim_next("worker")
        from core.task_plan import validate_task_plan
        plan = validate_task_plan(self.store.get(task["id"])["payload"]["task_plan"])
        self.store.initialize_task_plan(task["id"], "worker", plan)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=? AND event='task_plan_identity_pinned'",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.complete_task_plan_step(
                task["id"], "worker", plan, "research",
                expected_version=1, dispatch_nonce="integrity-dispatch",
                step_result={"invalid": "unreached"},
            )
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_execution_event_append_refuses_corrupted_task_history(self):
        task = self.store.submit("execution-event", {}, approval_required=False)
        self.store.claim_next("worker-a")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=? AND event='claimed'",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.record_execution_event(
                task["id"], "worker-a", "agent.started", {"user_chars": 12},
            )
        with self.store._session() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM agent_task_events WHERE task_id=?", (task["id"],)
            ).fetchone()[0]
        self.assertEqual(count, 2)

    def test_owner_event_reads_refuse_corrupted_task_history(self):
        task = self.store.submit(
            "owner-events", {}, owner_id="owner", session_id="session",
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET details_json=? WHERE task_id=?",
                ('{"forged":true}', task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.events_for_owner(
                task["id"], owner_id="owner", session_id="session",
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.get_completion_event_for_owner(
                task["id"], owner_id="owner", session_id="session",
            )

    def test_owner_task_read_refuses_corrupted_event_history(self):
        task = self.store.submit(
            "owner-read", {}, owner_id="owner", session_id="session",
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=?",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.get_for_owner(
                task["id"], owner_id="owner", session_id="session",
            )

    def test_tool_recovery_metadata_refuses_corrupted_event_history(self):
        task = self.store.submit(
            "tool-recovery", {}, approval_required=False,
            owner_id="owner", session_id="session",
        )
        self.store.claim_next("worker-a")
        action = {
            "kind": "structured_tool_call", "tool_name": "calendar.create",
            "call_id": "recovery-integrity", "arguments": {"title": "Review"},
        }
        self.store.request_tool_approval(
            task["id"], "worker-a", action,
            owner_id="owner", session_id="session",
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=? AND event='tool_approval_requested'",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.tool_action_recovery_metadata(task["id"])

    def test_worker_stops_when_task_event_history_is_corrupted(self):
        task = self.store.submit("worker-stop", {}, approval_required=False)
        self.store.claim_next("worker-a")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=? AND event='claimed'",
                (task["id"],),
            )
        self.assertTrue(self.store.worker_should_stop(task["id"], "worker-a"))

    def test_administrative_task_listing_refuses_corrupted_event_history(self):
        task = self.store.submit("admin-list", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=?",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.list_tasks()

    def test_recovery_inventory_marks_corrupted_event_history_invalid(self):
        task = self.store.submit("recovery-inventory", {"task_plan": {
            "schema_version": 1, "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
            ],
        }}, approval_required=False)
        self.store.claim_next("worker-a")
        from core.task_plan import validate_task_plan
        plan = validate_task_plan(self.store.get(task["id"])["payload"]["task_plan"])
        self.store.initialize_task_plan(task["id"], "worker-a", plan)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=? AND event='claimed'",
                (task["id"],),
            )
        candidates = self.store.list_task_plan_recovery_candidates()
        candidate = next(item for item in candidates if item["task_id"] == task["id"])
        self.assertEqual(candidate["integrity_status"], "invalid")
        self.assertIsNone(candidate["pending_step_id"])
        self.assertIsNone(candidate["plan_digest"])

    def test_idempotent_submission_reuse_refuses_corrupted_event_history(self):
        task = self.store.submit(
            "idempotent-integrity", {"request": "same"},
            idempotency_key="integrity-idempotency-key",
            approval_required=False,
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET event='forged' WHERE task_id=?",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain digest mismatch"):
            self.store.submit(
                "idempotent-integrity", {"request": "same"},
                idempotency_key="integrity-idempotency-key",
                approval_required=False,
            )

    def test_empty_event_chain_preserves_legacy_unverified_status(self):
        task = self.store.submit("empty-legacy-chain", {}, approval_required=False)
        with self.store._session() as db:
            db.execute("DELETE FROM agent_task_events WHERE task_id=?", (task["id"],))
            db.execute(
                "UPDATE agent_task_event_chain_state SET event_count=0,head_hash=?,"
                "integrity_status='legacy_unverified' WHERE task_id=?",
                ("0" * 64, task["id"]),
            )
        status = self.store.event_chain_status(task["id"])
        self.assertTrue(status["valid"])
        self.assertEqual(status["event_count"], 0)
        self.assertEqual(status["integrity_status"], "legacy_unverified")

    def test_empty_event_chain_rejects_nonzero_head(self):
        task = self.store.submit("empty-invalid-chain", {}, approval_required=False)
        with self.store._session() as db:
            db.execute("DELETE FROM agent_task_events WHERE task_id=?", (task["id"],))
            db.execute(
                "UPDATE agent_task_event_chain_state SET event_count=0,head_hash=? WHERE task_id=?",
                ("f" * 64, task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "task event chain head mismatch"):
            self.store.event_chain_status(task["id"])

    def test_event_chain_rejects_unknown_integrity_status(self):
        task = self.store.submit("invalid-chain-status", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_event_chain_state SET integrity_status='trusted_by_magic' "
                "WHERE task_id=?",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain integrity status is invalid"):
            self.store.event_chain_status(task["id"])

    def test_event_append_requires_active_transaction(self):
        task = self.store.submit("append-without-transaction", {}, approval_required=False)
        with self.store._session() as db:
            with self.assertRaisesRegex(RuntimeError, "requires an active write transaction"):
                self.store._event(db, task["id"], "uncommitted_append", {})

    def test_event_append_refuses_corrupted_existing_chain(self):
        task = self.store.submit("append-corrupted-chain", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_event_chain_state SET head_hash=? WHERE task_id=?",
                ("f" * 64, task["id"]),
            )
        with self.store._session() as db:
            db.execute("BEGIN IMMEDIATE")
            before = db.execute(
                "SELECT COUNT(*) FROM agent_task_events WHERE task_id=?", (task["id"],)
            ).fetchone()[0]
            with self.assertRaisesRegex(ValueError, "task event chain head or count mismatch"):
                self.store._event(db, task["id"], "forged_append", {})
            after = db.execute(
                "SELECT COUNT(*) FROM agent_task_events WHERE task_id=?", (task["id"],)
            ).fetchone()[0]
            self.assertEqual(after, before)

    def test_event_history_reads_reject_missing_task(self):
        with self.assertRaisesRegex(KeyError, "task not found"):
            self.store.events("missing-task-event-history")
        with self.assertRaisesRegex(KeyError, "task not found"):
            self.store.event_chain_status("missing-task-event-history")

    def test_event_chain_rejects_non_positive_global_sequence(self):
        task = self.store.submit("invalid-global-sequence", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_events SET sequence=0 WHERE task_id=? "
                "AND sequence=(SELECT MIN(sequence) FROM agent_task_events WHERE task_id=?)",
                (task["id"], task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "task event chain link is invalid"):
            self.store.event_chain_status(task["id"])

    def test_event_chain_rejects_malformed_head_metadata(self):
        task = self.store.submit("malformed-chain-head", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_event_chain_state SET head_hash=NULL WHERE task_id=?",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain state metadata is malformed"):
            self.store.event_chain_status(task["id"])

    def test_event_chain_rejects_negative_event_count(self):
        task = self.store.submit("negative-chain-count", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_event_chain_state SET event_count=-1 WHERE task_id=?",
                (task["id"],),
            )
        with self.assertRaisesRegex(ValueError, "task event chain state metadata is malformed"):
            self.store.event_chain_status(task["id"])

    def test_completion_persists_result_and_event_ledger(self):
        task = self.store.submit("test", {"n": 1}, approval_required=False)
        self.store.claim_next("worker")
        finished = self.store.complete(task["id"], "worker", {"passed": True})
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(finished["result"], {"passed": True})
        self.assertEqual([e["event"] for e in self.store.events(task["id"])],
                         ["submitted", "claimed", "succeeded"])

    def test_task_plan_cannot_succeed_before_checkpoint_is_complete(self):
        task = self.store.submit("agent", {"task_plan": {
            "schema_version": 1, "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
            ],
        }}, approval_required=False)
        self.store.claim_next("worker")
        from core.task_plan import validate_task_plan
        plan = validate_task_plan(self.store.get(task["id"])["payload"]["task_plan"])
        self.store.initialize_task_plan(task["id"], "worker", plan)
        forged_result = {
            "task_plan_completed_step_ids": ["research"],
            "task_plan_step_results": {"research": {"forged": True}},
        }
        with self.assertRaisesRegex(ValueError, "checkpoint is incomplete"):
            self.store.complete(task["id"], "worker", forged_result)
        stored = self.store.get(task["id"])
        self.assertEqual(stored["status"], "running")
        self.assertIsNone(stored["result"])
        self.assertNotIn("succeeded", [event["event"] for event in self.store.events(task["id"])])

    def test_task_plan_terminal_result_must_match_checkpoint_result_records(self):
        import hashlib
        import json
        from core.task_plan_results import build_step_result_record

        task = self.store.submit("agent", {"task_plan": {
            "schema_version": 1, "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
            ],
        }}, approval_required=False)
        self.store.claim_next("worker")
        plan = task["payload"]["task_plan"]
        checkpoint = self.store.initialize_task_plan(task["id"], "worker", plan)
        plan_digest = hashlib.sha256(json.dumps(
            plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        durable = build_step_result_record(
            task_id=task["id"], step_id="research", plan_digest=plan_digest,
            result={"answer": "durable"}, origin="handler_execution",
        )
        state = checkpoint["checkpoint"]["working_state"]
        state["task_plan_digest"] = plan_digest
        state["task_plan_completed_step_ids"] = ["research"]
        state["task_plan_step_results"] = {"research": durable}
        updated_checkpoint = checkpoint["checkpoint"]
        updated_checkpoint["completed_step_ids"] = ["research"]
        encoded = json.dumps(updated_checkpoint, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET checkpoint_json=?,digest=? WHERE task_id=?",
                (encoded, digest, task["id"]),
            )
        forged = build_step_result_record(
            task_id=task["id"], step_id="research", plan_digest=plan_digest,
            result={"answer": "forged"}, origin="handler_execution",
        )
        with self.assertRaisesRegex(ValueError, "differs from durable checkpoint"):
            self.store.complete(task["id"], "worker", {
                "task_plan_completed_step_ids": ["research"],
                "task_plan_step_results": {"research": forged},
                "task_plan_step_result_records_omitted": [],
            })
        self.assertEqual(self.store.get(task["id"])["status"], "running")
        self.assertIsNone(self.store.get(task["id"])["result"])

    def test_task_plan_terminal_completion_rejects_checkpoint_digest_tampering(self):
        task = self.store.submit("agent", {"task_plan": {
            "schema_version": 1, "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
            ],
        }}, approval_required=False)
        self.store.claim_next("worker")
        plan = task["payload"]["task_plan"]
        checkpoint = self.store.initialize_task_plan(task["id"], "worker", plan)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET digest=? WHERE task_id=?",
                ("0" * 64, task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "checkpoint integrity"):
            self.store.complete(task["id"], "worker", {
                "task_plan_completed_step_ids": ["research"],
                "task_plan_step_results": {"research": {"forged": True}},
            })
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_completion_rejects_oversized_result_at_storage_boundary(self):
        task = self.store.submit("test", {}, approval_required=False)
        self.store.claim_next("worker")
        with self.assertRaisesRegex(ValueError, "durable storage limit"):
            self.store.complete(task["id"], "worker", {"value": "x" * 1_000_001})
        stored = self.store.get(task["id"])
        self.assertEqual(stored["status"], "running")
        self.assertIsNone(stored["result"])
        self.assertNotIn("succeeded", [event["event"] for event in self.store.events(task["id"])])

    def test_completion_rejects_invalid_utf8_surrogate_without_finishing_task(self):
        task = self.store.submit("test", {}, approval_required=False)
        self.store.claim_next("worker")
        with self.assertRaisesRegex(ValueError, "strict UTF-8"):
            self.store.complete(task["id"], "worker", {"value": "\ud800"})
        stored = self.store.get(task["id"])
        self.assertEqual(stored["status"], "running")
        self.assertIsNone(stored["result"])

    def test_task_result_lookup_requires_exact_owner_and_session(self):
        task = self.store.submit(
            "research", {"goal": "private"},
            approval_required=False, owner_id="owner-a", session_id="conversation-a",
        )
        self.store.claim_next("worker")
        self.store.complete(task["id"], "worker", {"summary": "private result"})

        authorized = self.store.get_for_owner(
            task["id"], owner_id="owner-a", session_id="conversation-a",
        )
        self.assertEqual(authorized["result"], {"summary": "private result"})
        self.assertIsNone(self.store.get_for_owner(
            task["id"], owner_id="owner-b", session_id="conversation-a",
        ))
        self.assertIsNone(self.store.get_for_owner(
            task["id"], owner_id="owner-a", session_id="conversation-b",
        ))
        with self.assertRaises(ValueError):
            self.store.get_for_owner(
                task["id"], owner_id="owner-a", session_id="",
            )
        self.assertIsNone(self.store.get_for_owner(
            "missing-task", owner_id="owner-a", session_id="conversation-a",
        ))

    def test_unbound_legacy_task_is_not_visible_through_owner_scoped_lookup(self):
        task = self.store.submit("legacy", {}, approval_required=False)
        self.assertIsNone(self.store.get_for_owner(
            task["id"], owner_id="owner-a", session_id="conversation-a",
        ))

    def test_wrong_worker_cannot_complete_claimed_task(self):
        task = self.store.submit("test", {}, approval_required=False)
        self.store.claim_next("worker-a")
        with self.assertRaisesRegex(ValueError, "not owned"):
            self.store.complete(task["id"], "worker-b", {"ok": True})
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_retry_respects_attempt_budget(self):
        task = self.store.submit("test", {}, approval_required=False, max_attempts=2)
        self.store.claim_next("worker")
        retried = self.store.fail(task["id"], "worker", "transient", retryable=True)
        self.assertEqual(retried["status"], "queued")
        self.store.claim_next("worker")
        failed = self.store.fail(task["id"], "worker", "still failing", retryable=True)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["attempts"], 2)

    def test_cancelled_task_cannot_be_claimed_or_completed(self):
        task = self.store.submit("test", {}, approval_required=False)
        self.store.cancel(task["id"], requested_by="owner")
        self.assertIsNone(self.store.claim_next("worker"))
        self.assertEqual(self.store.get(task["id"])["status"], "cancelled")

    def test_cancelling_queued_approved_action_expires_unclaimed_approval(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'calendar.create', 'call_id': 'cancel-call', 'arguments': {'title': 'Do not run'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session')
        self.store.approve_tool_action(
            task['id'], owner_id='owner', session_id='session',
            action_digest=pending['action_digest'], approved_by='owner',
        )
        cancelled = self.store.cancel_for_owner(
            task['id'], owner_id='owner', session_id='session', task_type='agent',
        )
        self.assertEqual(cancelled['status'], 'cancelled')
        recovery = self.store.tool_action_recovery_metadata(task['id'])
        self.assertEqual(recovery['status'], 'expired')
        self.assertIsNone(self.store.claim_next('worker-b'))
        self.assertEqual(self.store.get(task['id'])['status'], 'cancelled')

    def test_lease_expiry_requeues_until_attempt_limit(self):
        task = self.store.submit("test", {}, approval_required=False, max_attempts=2)
        first = self.store.claim_next("worker-a", lease_seconds=1)
        # Set an expired lease directly to avoid a timing-dependent sleep.
        with self.store._session() as db:
            db.execute("UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (task["id"],))
        second = self.store.claim_next("worker-b")
        self.assertEqual(second["id"], task["id"])
        self.assertEqual(second["attempts"], 2)
        with self.store._session() as db:
            db.execute("UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (task["id"],))
        self.assertIsNone(self.store.claim_next("worker-c"))
        self.assertEqual(self.store.get(task["id"])["status"], "failed")

    def test_invalid_timezone_naive_worker_lease_is_quarantined_without_replay(self):
        task = self.store.submit("agent", {}, approval_required=False, max_attempts=3)
        claimed = self.store.claim_next("worker-a", lease_seconds=60)
        self.assertEqual(claimed["id"], task["id"])
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2099-01-01T00:00:00", task["id"]),
            )
        self.assertIsNone(self.store.claim_next("worker-b"))
        current = self.store.get(task["id"])
        self.assertEqual(current["status"], "failed")
        self.assertEqual(current["attempts"], 1)
        self.assertIsNone(current["worker_id"])
        self.assertEqual(self.store.events(task["id"])[-1]["event"], "worker_lease_invalid")

    def test_expired_cancel_requested_task_is_never_requeued(self):
        task = self.store.submit("agent", {}, approval_required=False, max_attempts=3)
        self.store.claim_next("worker-a", lease_seconds=1)
        self.store.cancel(task["id"], requested_by="owner")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                (task["id"],),
            )
        self.assertIsNone(self.store.claim_next("worker-b"))
        finished = self.store.get(task["id"])
        self.assertEqual(finished["status"], "cancelled")
        self.assertEqual(finished["attempts"], 1)
        self.assertIsNone(finished["worker_id"])
        self.assertEqual(self.store.events(task["id"])[-1]["event"], "cancellation_finalized_after_lease_expiry")

    def test_heartbeat_preserves_pending_cancellation_until_worker_acknowledges(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a", lease_seconds=30)
        self.store.cancel(task["id"], requested_by="owner")
        heartbeat = self.store.heartbeat(task["id"], "worker-a", lease_seconds=30)
        self.assertEqual(heartbeat["status"], "running")
        self.assertTrue(heartbeat["cancel_requested"])
        self.assertEqual(heartbeat["worker_id"], "worker-a")
        self.assertTrue(self.store.worker_should_stop(task["id"], "worker-a"))

    def test_repeated_running_cancellation_is_idempotent(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        first = self.store.cancel(task["id"], requested_by="owner")
        second = self.store.cancel(task["id"], requested_by="owner")
        self.assertEqual(first["status"], "running")
        self.assertEqual(second["status"], "running")
        self.assertEqual([e["event"] for e in self.store.events(task["id"])].count("cancellation_requested"), 1)

    def test_cancellation_acknowledgement_requires_current_worker_and_request(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        with self.assertRaisesRegex(ValueError, "not owned"):
            self.store.finish_cancelled(task["id"], "worker-b")
        with self.assertRaisesRegex(ValueError, "has not been requested"):
            self.store.finish_cancelled(task["id"], "worker-a")

    def test_worker_stop_signal_tracks_cancel_and_ownership_loss(self):
        task = self.store.submit("agent", {}, approval_required=False)
        claimed = self.store.claim_next("worker-a")
        self.assertFalse(self.store.worker_should_stop(task["id"], "worker-a"))
        cancelled = self.store.cancel(task["id"], requested_by="owner")
        self.assertEqual(cancelled["status"], "running")
        self.assertTrue(cancelled["cancel_requested"])
        self.assertEqual(cancelled["worker_id"], "worker-a")
        self.assertTrue(self.store.worker_should_stop(task["id"], "worker-a"))
        self.assertTrue(self.store.worker_should_stop("missing-task", "worker-a"))
        self.assertEqual(self.store.get(task["id"])["status"], "running")
        finished = self.store.finish_cancelled(task["id"], "worker-a")
        self.assertEqual(finished["status"], "cancelled")
        self.assertIsNone(finished["worker_id"])
        self.assertEqual(self.store.events(task["id"])[-1]["event"], "cancellation_acknowledged")

    def test_worker_stop_signal_rejects_invalid_identity(self):
        with self.assertRaisesRegex(ValueError, "worker_id"):
            self.store.worker_should_stop("task", " ")

    def test_execution_events_are_correlated_and_sanitized(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        self.store.record_execution_event(
            task["id"], "worker-a", "agent.started",
            {"user_chars": 42, "tool_count": 2},
        )
        self.store.record_execution_event(
            task["id"], "worker-a", "agent.tools_blocked",
            {"reason": "approval_required", "proposed_calls": 1, "model_turns": 1},
        )
        events = self.store.events(task["id"])
        self.assertEqual(events[-2]["event"], "agent.started")
        self.assertEqual(events[-1]["details"]["reason"], "approval_required")

    def test_execution_events_reject_untrusted_payloads_and_wrong_workers(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        with self.assertRaisesRegex(ValueError, "not owned"):
            self.store.record_execution_event(
                task["id"], "worker-b", "agent.started", {"user_chars": 1}
            )
        with self.assertRaisesRegex(ValueError, "not allowed"):
            self.store.record_execution_event(
                task["id"], "worker-a", "agent.completed", {"text": "private output"}
            )
        with self.assertRaisesRegex(ValueError, "not allowed"):
            self.store.record_execution_event(
                task["id"], "worker-a", "custom.event", {}
            )

    def test_task_tool_approval_pauses_and_resumes_exact_action(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'calendar.create', 'call_id': 'call-1', 'arguments': {'title': 'Planning', 'day': 'Friday'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session')
        self.assertEqual(pending['status'], 'pending')
        self.assertEqual(self.store.get(task['id'])['status'], 'queued')
        self.assertTrue(self.store.get(task['id'])['awaiting_tool_approval'])
        self.assertIsNone(self.store.claim_next('worker-b'))
        with self.assertRaisesRegex(ValueError, 'identity mismatch'):
            self.store.approve_tool_action(task['id'], owner_id='other-owner', session_id='session', action_digest=pending['action_digest'], approved_by='other-owner')
        with self.assertRaisesRegex(ValueError, 'digest'):
            self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest='0' * 64, approved_by='owner')
        approved = self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest=pending['action_digest'], approved_by='owner')
        self.assertEqual(approved['status'], 'approved')
        claimed = self.store.claim_next('worker-b')
        self.assertEqual(claimed['id'], task['id'])
        with self.assertRaisesRegex(ValueError, 'not owned'):
            self.store.get_approved_tool_action(task['id'], 'worker-a')
        resumed = self.store.get_approved_tool_action(task['id'], 'worker-b')
        self.assertEqual(resumed['action'], action)
        self.assertEqual(resumed['action_digest'], pending['action_digest'])
        self.assertIsNone(self.store.get_approved_tool_action(task['id'], 'worker-b'))

    def test_claimed_approved_action_is_not_replayed_after_worker_lease_expiry(self):
        task = self.store.submit('agent', {}, approval_required=False, max_attempts=3, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a', lease_seconds=30)
        action = {'kind': 'structured_tool_call', 'tool_name': 'calendar.create', 'call_id': 'call-lease', 'arguments': {'title': 'One time'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session')
        self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest=pending['action_digest'], approved_by='owner')
        self.store.claim_next('worker-b', lease_seconds=30)
        self.assertIsNotNone(self.store.get_approved_tool_action(task['id'], 'worker-b'))
        self.store.cancel(task['id'], requested_by='owner')
        with self.store._session() as db:
            db.execute("UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?", (task['id'],))
        self.assertIsNone(self.store.claim_next('worker-c'))
        finished = self.store.get(task['id'])
        self.assertEqual(finished['status'], 'failed')
        self.assertEqual(finished['attempts'], 2)
        self.assertIn('requires recovery', finished['error'])
        self.assertEqual(self.store.events(task['id'])[-1]['event'], 'tool_action_claimed_worker_lease_expired')

    def test_completed_approved_action_is_not_hidden_by_cancellation_on_lease_expiry(self):
        task = self.store.submit(
            "agent", {}, approval_required=False, max_attempts=3,
            owner_id="owner", session_id="session",
        )
        self.store.claim_next("worker-a", lease_seconds=30)
        action = {
            "kind": "structured_tool_call", "tool_name": "calendar.create",
            "call_id": "completed-action-cancelled", "arguments": {"title": "Already done"},
        }
        pending = self.store.request_tool_approval(
            task["id"], "worker-a", action, owner_id="owner", session_id="session",
        )
        self.store.approve_tool_action(
            task["id"], owner_id="owner", session_id="session",
            action_digest=pending["action_digest"], approved_by="owner",
        )
        self.store.claim_next("worker-b", lease_seconds=30)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_tool_approvals SET claimed_by=?,claimed_at=?,completed_at=? WHERE task_id=?",
                ("worker-b", "2026-12-12T00:00:00+00:00", "2026-12-12T00:00:01+00:00", task["id"]),
            )
        self.store.cancel(task["id"], requested_by="owner")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                (task["id"],),
            )

        self.assertIsNone(self.store.claim_next("worker-c"))
        stored = self.store.get(task["id"])
        self.assertEqual(stored["status"], "failed")
        self.assertIn("requires recovery", stored["error"])
        self.assertEqual(
            self.store.events(task["id"])[-1]["event"],
            "tool_action_completed_worker_lease_expired",
        )

    def test_deadline_cannot_hide_completed_claimed_tool_action_behind_cancellation(self):
        from datetime import datetime, timedelta, timezone

        task = self.store.submit(
            "agent", {}, approval_required=False, max_attempts=3,
            owner_id="owner", session_id="session",
        )
        self.store.claim_next("worker-a", lease_seconds=60)
        action = {
            "kind": "structured_tool_call", "tool_name": "calendar.create",
            "call_id": "deadline-completed-action", "arguments": {"title": "Already executed"},
        }
        pending = self.store.request_tool_approval(
            task["id"], "worker-a", action, owner_id="owner", session_id="session",
        )
        self.store.approve_tool_action(
            task["id"], owner_id="owner", session_id="session",
            action_digest=pending["action_digest"], approved_by="owner",
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_tool_approvals SET claimed_by=?,claimed_at=?,completed_at=? WHERE task_id=?",
                ("worker-a", "2026-12-12T00:00:00+00:00", "2026-12-12T00:00:01+00:00", task["id"]),
            )
        self.store.cancel(task["id"], requested_by="owner")
        expired_deadline = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at=? WHERE id=?",
                (expired_deadline, task["id"]),
            )

        finished = self.store.heartbeat(task["id"], "worker-a", lease_seconds=30)
        self.assertEqual(finished["status"], "failed")
        self.assertIn("continuation requires recovery", finished["error"])
        self.assertEqual(
            self.store.events(task["id"])[-1]["event"],
            "approved_tool_action_deadline_expired_recovery_required",
        )

    def test_worker_cannot_ack_cancel_as_safe_after_claiming_tool_action(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'calendar.create', 'call_id': 'cancel-race', 'arguments': {'title': 'May have executed'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session')
        self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest=pending['action_digest'], approved_by='owner')
        self.store.claim_next('worker-b')
        self.store.get_approved_tool_action(task['id'], 'worker-b')
        self.store.cancel(task['id'], requested_by='owner')
        finished = self.store.finish_cancelled(task['id'], 'worker-b')
        self.assertEqual(finished['status'], 'failed')
        self.assertIn('requires recovery', finished['error'])

    def test_tool_action_completion_requires_exact_completed_execution_ledger(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'calendar.create', 'call_id': 'ledger-call', 'arguments': {'title': 'Reviewed'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session')
        self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest=pending['action_digest'], approved_by='owner')
        self.store.claim_next('worker-b')
        claimed = self.store.get_approved_tool_action(task['id'], 'worker-b')
        ledger = SQLiteToolExecutionLedger(str(Path(self.temp.name) / 'tool-ledger.sqlite3'))
        with self.assertRaisesRegex(ValueError, 'does not confirm'):
            self.store.mark_approved_tool_action_completed(task['id'], 'worker-b', ledger)
        ledger.prepare(claimed['execution_id'], action['call_id'], action['tool_name'], action['arguments'])
        ledger.claim(claimed['execution_id'], action['call_id'])
        ledger.mark_started(claimed['execution_id'], action['call_id'])
        ledger.complete(claimed['execution_id'], action['call_id'])
        confirmed = self.store.mark_approved_tool_action_completed(task['id'], 'worker-b', ledger)
        self.assertEqual(confirmed['status'], 'completed')
        finished = self.store.complete(task['id'], 'worker-b', {'tool_completed': True})
        self.assertEqual(finished['status'], 'succeeded')
        self.assertEqual(self.store.events(task['id'])[-2]['event'], 'tool_action_execution_confirmed')

    def test_expired_lease_cannot_confirm_approved_tool_action(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a', lease_seconds=30)
        action = {'kind': 'structured_tool_call', 'tool_name': 'calendar.create',
                  'call_id': 'expired-confirm', 'arguments': {'title': 'Lease fenced'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action,
                                                   owner_id='owner', session_id='session')
        self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session',
                                       action_digest=pending['action_digest'], approved_by='owner')
        ledger = SQLiteToolExecutionLedger(str(Path(self.temp.name) / 'expired-tool-ledger.sqlite3'))
        claimed = self.store.get_approved_tool_action(task['id'], 'worker-a')
        ledger.prepare(claimed['execution_id'], action['call_id'], action['tool_name'], action['arguments'])
        ledger.claim(claimed['execution_id'], action['call_id'])
        ledger.mark_started(claimed['execution_id'], action['call_id'])
        ledger.complete(claimed['execution_id'], action['call_id'])
        with self.store._session() as db:
            db.execute("UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                       (task['id'],))
        self.assertTrue(self.store.worker_should_stop(task['id'], 'worker-a'))
        with self.assertRaisesRegex(ValueError, 'lease has expired'):
            self.store.mark_approved_tool_action_completed(task['id'], 'worker-a', ledger)

    def test_expired_worker_lease_cannot_request_tool_approval(self):
        task = self.store.submit('agent', {}, approval_required=False,
                                 owner_id='owner', session_id='session')
        self.store.claim_next('worker-a', lease_seconds=30)
        action = {'kind': 'structured_tool_call', 'tool_name': 'calendar.create',
                  'call_id': 'expired-request', 'arguments': {'title': 'Must not queue'}}
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                (task['id'],),
            )
        with self.assertRaisesRegex(ValueError, 'lease has expired'):
            self.store.request_tool_approval(
                task['id'], 'worker-a', action, owner_id='owner', session_id='session',
            )
        stored = self.store.get(task['id'])
        self.assertEqual(stored['status'], 'running')
        self.assertFalse(stored['awaiting_tool_approval'])
        self.assertIsNone(self.store.tool_action_recovery_metadata(task['id']))

    def test_task_tool_approval_requires_running_worker_and_valid_snapshot(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        with self.assertRaisesRegex(ValueError, 'not owned'):
            self.store.request_tool_approval(task['id'], 'worker-a', {}, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        with self.assertRaisesRegex(ValueError, 'snapshot'):
            self.store.request_tool_approval(task['id'], 'worker-a', {'kind': 'shell'}, owner_id='owner', session_id='session')

    def test_task_tool_approval_cannot_be_reapproved(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'files.read', 'call_id': 'call-2', 'arguments': {'path': 'README.md'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session')
        self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest=pending['action_digest'], approved_by='owner')
        with self.assertRaisesRegex(ValueError, 'no pending'):
            self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest=pending['action_digest'], approved_by='owner')

    def test_deadline_heartbeat_preserves_unresolved_approved_tool_recovery(self):
        task = self.store.submit(
            "agent", {}, approval_required=False,
            owner_id="owner", session_id="session",
        )
        self.store.claim_next("worker-a")
        action = {
            "kind": "structured_tool_call", "tool_name": "files.read",
            "call_id": "deadline-recovery-1", "arguments": {"path": "README.md"},
        }
        pending = self.store.request_tool_approval(
            task["id"], "worker-a", action,
            owner_id="owner", session_id="session",
        )
        self.store.approve_tool_action(
            task["id"], owner_id="owner", session_id="session",
            action_digest=pending["action_digest"], approved_by="owner",
        )
        claimed = self.store.claim_next("worker-b")
        self.assertEqual(claimed["id"], task["id"])
        dispatched = self.store.get_approved_tool_action(task["id"], "worker-b")
        self.assertEqual(dispatched["action"], action)
        self.store.cancel(task["id"], requested_by="owner")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )

        expired = self.store.heartbeat(task["id"], "worker-b")
        self.assertEqual(expired["status"], "failed")
        self.assertEqual(
            expired["error"], "approved tool action outcome requires recovery"
        )
        self.assertIsNone(expired["worker_id"])
        events = [event["event"] for event in self.store.events(task["id"])]
        self.assertIn(
            "approved_tool_action_deadline_expired_recovery_required", events
        )
        self.assertNotIn("cancellation_finalized", events)

    def test_cancel_and_deadline_expiry_invalidate_pending_tool_approval(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'files.read', 'call_id': 'call-3', 'arguments': {'path': 'README.md'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session')
        self.store.cancel(task['id'], requested_by='owner')
        with self.store._session() as db:
            row = db.execute('SELECT status FROM agent_task_tool_approvals WHERE task_id=?', (task['id'],)).fetchone()
        self.assertEqual(row['status'], 'expired')
        self.assertFalse(self.store.get(task['id'])['awaiting_tool_approval'])

    def test_expired_tool_approval_is_committed_as_terminal(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'files.read', 'call_id': 'call-4', 'arguments': {'path': 'README.md'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session', expires_in_seconds=1)
        with self.store._session() as db:
            db.execute("UPDATE agent_task_tool_approvals SET expires_at='2000-01-01T00:00:00+00:00' WHERE task_id=?", (task['id'],))
        outcome = self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest=pending['action_digest'], approved_by='owner')
        self.assertEqual(outcome['status'], 'expired')
        self.assertEqual(self.store.get(task['id'])['status'], 'failed')
        with self.store._session() as db:
            row = db.execute('SELECT status FROM agent_task_tool_approvals WHERE task_id=?', (task['id'],)).fetchone()
        self.assertEqual(row['status'], 'expired')

    def test_task_tool_approval_rejects_mismatched_approver_label(self):
        task = self.store.submit('agent', {}, approval_required=False, owner_id='owner', session_id='session')
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'files.read', 'call_id': 'call-5', 'arguments': {'path': 'README.md'}}
        pending = self.store.request_tool_approval(task['id'], 'worker-a', action, owner_id='owner', session_id='session')
        with self.assertRaisesRegex(ValueError, 'authenticated owner'):
            self.store.approve_tool_action(task['id'], owner_id='owner', session_id='session', action_digest=pending['action_digest'], approved_by='other')

    def test_task_identity_is_required_and_scoped_for_approval_and_idempotency(self):
        unbound = self.store.submit('agent', {}, approval_required=False)
        self.store.claim_next('worker-a')
        action = {'kind': 'structured_tool_call', 'tool_name': 'files.read', 'call_id': 'identity-1', 'arguments': {'path': 'README.md'}}
        with self.assertRaisesRegex(ValueError, 'owner/session identity mismatch'):
            self.store.request_tool_approval(unbound['id'], 'worker-a', action, owner_id='owner', session_id='session')
        first = self.store.submit('agent', {}, idempotency_key='owner-scoped-key', owner_id='owner-a', session_id='session-a')
        with self.assertRaisesRegex(ValueError, 'another task identity'):
            self.store.submit('agent', {}, idempotency_key='owner-scoped-key', owner_id='owner-b', session_id='session-b')
        self.assertNotIn('owner_hash', first)
        self.assertNotIn('session_hash', first)

    def test_invalid_payload_and_budgets_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "JSON-compatible"):
            self.store.submit("test", {"not_json": object()})
        with self.assertRaisesRegex(ValueError, "max_attempts"):
            self.store.submit("test", {}, max_attempts=0)
        with self.assertRaisesRegex(ValueError, "budget_tokens"):
            self.store.submit("test", {}, budget_tokens=-1)

    def test_rejects_non_persistent_memory_database(self):
        with self.assertRaisesRegex(ValueError, "persistent database path"):
            TaskStore(":memory:")

    def test_reopens_database_and_lists_by_status(self):
        task = self.store.submit("test", {"x": 1}, approval_required=False)
        reopened = TaskStore(Path(self.temp.name) / "tasks.sqlite3")
        self.assertEqual(reopened.get(task["id"])["payload"], {"x": 1})
        self.assertEqual(len(reopened.list_tasks(status="queued")), 1)


    def test_checkpoint_is_versioned_integrity_checked_and_resumable_by_new_worker(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        checkpoint = {
            "schema_version": 1,
            "completed_step_ids": ["research", "outline"],
            "pending_step_id": "draft",
            "working_state": {"cursor": 3, "facts": ["a", "b"]},
        }
        first = self.store.save_checkpoint(task["id"], "worker-a", checkpoint, expected_version=0)
        self.assertEqual(first["version"], 1)
        self.assertEqual(self.store.get_checkpoint(task["id"], "worker-a")["checkpoint"], checkpoint)
        self.store.fail(task["id"], "worker-a", "worker interrupted", retryable=True)
        self.store.claim_next("worker-b")
        resumed = self.store.get_checkpoint(task["id"], "worker-b")
        self.assertEqual(resumed["version"], 1)
        self.assertEqual(resumed["checkpoint"]["completed_step_ids"], ["research", "outline"])
        second = self.store.save_checkpoint(
            task["id"], "worker-b", {**checkpoint, "completed_step_ids": ["research", "outline", "draft"],
            "pending_step_id": None}, expected_version=1,
        )
        self.assertEqual(second["version"], 2)
        self.assertEqual(
            [event["event"] for event in self.store.events(task["id"])].count("checkpoint_saved"), 2
        )

    def test_task_plan_recovery_inventory_is_bounded_and_sanitized(self):
        task = self.store.submit(
            "agent", {"private": "payload"}, approval_required=False,
            owner_id="owner-secret", session_id="session-secret",
        )
        self.store.claim_next("worker-a")
        checkpoint = {
            "schema_version": 1,
            "completed_step_ids": [],
            "pending_step_id": "research",
            "working_state": {"task_plan_digest": "a" * 64},
        }
        self.store.save_checkpoint(task["id"], "worker-a", checkpoint, expected_version=0)

        candidates = self.store.list_task_plan_recovery_candidates(limit=10)
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["task_id"], task["id"])
        self.assertEqual(candidate["pending_step_id"], "research")
        self.assertEqual(candidate["plan_digest"], "a" * 64)
        self.assertEqual(candidate["checkpoint_version"], 1)
        self.assertNotIn("payload", candidate)
        self.assertNotIn("owner_hash", candidate)
        self.assertNotIn("session_hash", candidate)
        self.assertNotIn("working_state", candidate)

    def test_task_plan_recovery_inventory_rejects_checkpoint_tampering(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        checkpoint = {
            "schema_version": 1,
            "completed_step_ids": [],
            "pending_step_id": "research",
            "working_state": {"task_plan_digest": "b" * 64},
        }
        self.store.save_checkpoint(task["id"], "worker-a", checkpoint, expected_version=0)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET checkpoint_json=? WHERE task_id=?",
                ('{"schema_version":1}', task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.store.list_task_plan_recovery_candidates(limit=10)

    def test_task_plan_step_completion_is_atomic_and_dependency_aware(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        plan = {
            "schema_version": 1,
            "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
                {"id": "draft", "title": "Draft", "depends_on": ["research"]},
            ],
        }
        first = self.store.complete_task_plan_step(
            task["id"], "worker-a", plan, "research", expected_version=0,
        )
        self.assertEqual(first["version"], 1)
        self.assertEqual(
            first["checkpoint"]["working_state"]["task_plan_completed_step_ids"],
            ["research"],
        )
        second = self.store.complete_task_plan_step(
            task["id"], "worker-a", plan, "draft", expected_version=1,
        )
        self.assertEqual(second["version"], 2)
        self.assertEqual(
            second["checkpoint"]["working_state"]["task_plan_completed_step_ids"],
            ["research", "draft"],
        )
        self.assertEqual(
            [event["event"] for event in self.store.events(task["id"])].count(
                "task_plan_step_completed"
            ),
            2,
        )

    def test_task_plan_progress_rejects_plan_drift(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        plan = {
            "schema_version": 1,
            "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
                {"id": "draft", "title": "Draft", "depends_on": ["research"]},
            ],
        }
        self.store.complete_task_plan_step(
            task["id"], "worker-a", plan, "research", expected_version=0,
        )
        changed_plan = {
            "schema_version": 1,
            "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
                {"id": "draft", "title": "Publish externally", "depends_on": ["research"]},
            ],
        }
        with self.assertRaisesRegex(ValueError, "task plan changed"):
            self.store.complete_task_plan_step(
                task["id"], "worker-a", changed_plan, "draft", expected_version=1,
            )
        checkpoint = self.store.get_checkpoint(task["id"], "worker-a")
        self.assertEqual(checkpoint["version"], 1)
        self.assertEqual(
            checkpoint["checkpoint"]["working_state"]["task_plan_completed_step_ids"],
            ["research"],
        )

    def test_task_plan_step_completion_rejects_out_of_order_and_stale_updates(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        plan = {
            "schema_version": 1,
            "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
                {"id": "draft", "title": "Draft", "depends_on": ["research"]},
            ],
        }
        with self.assertRaisesRegex(ValueError, "not currently ready"):
            self.store.complete_task_plan_step(
                task["id"], "worker-a", plan, "draft", expected_version=0,
            )
        self.assertIsNone(self.store.get_checkpoint(task["id"], "worker-a"))
        self.store.complete_task_plan_step(
            task["id"], "worker-a", plan, "research", expected_version=0,
        )
        with self.assertRaisesRegex(ValueError, "version conflict"):
            self.store.complete_task_plan_step(
                task["id"], "worker-a", plan, "draft", expected_version=0,
            )

    def test_checkpoint_compare_and_swap_rejects_stale_writer(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        checkpoint = {"schema_version": 1, "completed_step_ids": [], "pending_step_id": "step-1", "working_state": {}}
        self.store.save_checkpoint(task["id"], "worker-a", checkpoint, expected_version=0)
        with self.assertRaisesRegex(ValueError, "version conflict"):
            self.store.save_checkpoint(task["id"], "worker-a", checkpoint, expected_version=0)

    def test_checkpoint_requires_current_worker_lease(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        checkpoint = {"schema_version": 1, "completed_step_ids": [], "pending_step_id": None, "working_state": {}}
        with self.assertRaisesRegex(ValueError, "not owned"):
            self.store.save_checkpoint(task["id"], "worker-b", checkpoint)
        with self.assertRaisesRegex(ValueError, "not owned"):
            self.store.get_checkpoint(task["id"], "worker-b")

    def test_checkpoint_rejects_malformed_or_oversized_snapshots(self):
        task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        invalid = [
            {"schema_version": 2, "completed_step_ids": [], "pending_step_id": None, "working_state": {}},
            {"schema_version": 1, "completed_step_ids": ["x", "x"], "pending_step_id": None, "working_state": {}},
            {"schema_version": 1, "completed_step_ids": ["x"], "pending_step_id": "x", "working_state": {}},
            {"schema_version": 1, "completed_step_ids": [], "pending_step_id": None, "working_state": {"x": float("nan")}},
        ]
        for checkpoint in invalid:
            with self.subTest(checkpoint=checkpoint):
                with self.assertRaises(ValueError):
                    self.store.save_checkpoint(task["id"], "worker-a", checkpoint)
        oversized = {"schema_version": 1, "completed_step_ids": [], "pending_step_id": None, "working_state": {"blob": "x" * 66000}}
        with self.assertRaisesRegex(ValueError, "65536-byte"):
            self.store.save_checkpoint(task["id"], "worker-a", oversized)

    def test_checkpoint_cannot_claim_progress_during_uncertain_tool_side_effect(self):
        task = self.store.submit("agent", {}, approval_required=False, owner_id="owner", session_id="session")
        self.store.claim_next("worker-a")
        action = {"kind": "structured_tool_call", "tool_name": "calendar.create", "call_id": "uncertain", "arguments": {"title": "May execute"}}
        pending = self.store.request_tool_approval(task["id"], "worker-a", action, owner_id="owner", session_id="session")
        self.store.approve_tool_action(task["id"], owner_id="owner", session_id="session",
                                       action_digest=pending["action_digest"], approved_by="owner")
        self.store.claim_next("worker-b")
        self.store.get_approved_tool_action(task["id"], "worker-b")
        checkpoint = {"schema_version": 1, "completed_step_ids": ["calendar-create"], "pending_step_id": None, "working_state": {}}
        with self.assertRaisesRegex(ValueError, "uncertain outcome"):
            self.store.save_checkpoint(task["id"], "worker-b", checkpoint)


    def test_task_plan_recovery_does_not_requeue_when_deadline_expires_before_release(self):
        import hashlib
        import json
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        import yuki_agent_runtime

        plan = {
            "schema_version": 1,
            "steps": [{"id": "research", "title": "Research", "depends_on": []}],
        }
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        canonical = json.dumps(
            plan, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        self.store.save_checkpoint(
            task["id"], "worker-a",
            {
                "schema_version": 1,
                "completed_step_ids": [],
                "pending_step_id": "research",
                "working_state": {
                    "task_plan_digest": hashlib.sha256(canonical).hexdigest(),
                    "task_plan_dispatch_nonce_sha256": "9" * 64,
                },
            },
            expected_version=0,
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )
        self.assertIsNone(self.store.claim_next("worker-b"))
        recovery = self.store.claim_task_plan_recovery(
            task["id"], "operator-recovery", expected_version=1,
            step_id="research", actor_id="admin",
        )
        lease_expiry = datetime.fromisoformat(recovery["lease_expires_at"])
        entry = lease_expiry - timedelta(seconds=3)
        release = lease_expiry - timedelta(seconds=1)
        deadline = entry + timedelta(seconds=1)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at=? WHERE id=?",
                (deadline.isoformat(), task["id"]),
            )

        with patch.object(
            yuki_agent_runtime, "_stamp",
            side_effect=[entry.isoformat(), release.isoformat(), release.isoformat()],
        ):
            resolved = self.store.resolve_task_plan_step_recovery(
                task["id"], recovery["worker_id"], plan, "research",
                expected_version=1, resolution="confirmed_not_executed",
                resolution_reference="incident-123", actor_id="admin",
            )

        self.assertEqual(self.store.get(task["id"])["status"], "failed")
        self.assertEqual(
            self.store.get(task["id"])["error"],
            "task deadline expired during recovery",
        )
        self.assertEqual(resolved["version"], 2)
        self.assertEqual(
            self.store.events(task["id"])[-1]["details"]["next_task_status"],
            "failed",
        )


    def test_task_plan_recovery_treats_malformed_deadline_as_expired(self):
        import hashlib
        import json

        plan = {
            "schema_version": 1,
            "steps": [{"id": "research", "title": "Research", "depends_on": []}],
        }
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        canonical = json.dumps(
            plan, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        self.store.save_checkpoint(
            task["id"], "worker-a",
            {
                "schema_version": 1,
                "completed_step_ids": [],
                "pending_step_id": "research",
                "working_state": {
                    "task_plan_digest": hashlib.sha256(canonical).hexdigest(),
                    "task_plan_dispatch_nonce_sha256": "8" * 64,
                },
            },
            expected_version=0,
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=?,deadline_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", "not-a-valid-deadline", task["id"]),
            )
        self.assertIsNone(self.store.claim_next("worker-b"))
        recovery = self.store.claim_task_plan_recovery(
            task["id"], "operator-recovery", expected_version=1,
            step_id="research", actor_id="admin",
        )

        resolved = self.store.resolve_task_plan_step_recovery(
            task["id"], recovery["worker_id"], plan, "research",
            expected_version=1, resolution="confirmed_not_executed",
            resolution_reference="incident-malformed-deadline", actor_id="admin",
        )

        final_task = self.store.get(task["id"])
        self.assertEqual(final_task["status"], "failed")
        self.assertEqual(final_task["error"], "task deadline expired during recovery")
        self.assertEqual(resolved["version"], 2)
        self.assertEqual(
            self.store.events(task["id"])[-1]["details"]["next_task_status"],
            "failed",
        )

    def test_task_plan_recovery_rejects_result_provenance_from_another_operator(self):
        import hashlib
        import json
        from core.task_plan_results import build_step_result_record

        plan = {
            "schema_version": 1,
            "steps": [{"id": "research", "title": "Research", "depends_on": []}],
        }
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        canonical = json.dumps(
            plan, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        plan_digest = hashlib.sha256(canonical).hexdigest()
        self.store.save_checkpoint(
            task["id"], "worker-a",
            {
                "schema_version": 1,
                "completed_step_ids": [],
                "pending_step_id": "research",
                "working_state": {
                    "task_plan_digest": plan_digest,
                    "task_plan_dispatch_nonce_sha256": "7" * 64,
                },
            },
            expected_version=0,
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )
        recovery = self.store.claim_task_plan_recovery(
            task["id"], "operator-recovery", expected_version=1,
            step_id="research", actor_id="admin",
        )
        forged = build_step_result_record(
            task_id=task["id"], step_id="research", plan_digest=plan_digest,
            result={"status": "completed"}, origin="operator_recovery",
            actor_id="different-admin", resolution_reference="different-incident",
        )

        with self.assertRaisesRegex(ValueError, "does not match the audit operation"):
            self.store.resolve_task_plan_step_recovery(
                task["id"], recovery["worker_id"], plan, "research",
                expected_version=1, resolution="confirmed_completed",
                resolution_reference="incident-123", actor_id="admin",
                step_result=forged,
            )

        self.assertEqual(self.store.get_checkpoint(task["id"], recovery["worker_id"])["version"], 1)
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_finish_cancelled_preserves_pending_task_plan_recovery(self):
        import hashlib
        import json

        plan = {
            "schema_version": 1,
            "steps": [{"id": "research", "title": "Research", "depends_on": []}],
        }
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        canonical = json.dumps(
            plan, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        self.store.save_checkpoint(
            task["id"], "worker-a",
            {
                "schema_version": 1,
                "completed_step_ids": [],
                "pending_step_id": "research",
                "working_state": {
                    "task_plan_digest": hashlib.sha256(canonical).hexdigest(),
                    "task_plan_dispatch_nonce_sha256": "c" * 64,
                },
            },
            expected_version=0,
        )
        self.store.cancel(task["id"], requested_by="owner")

        finalized = self.store.finish_cancelled(task["id"], "worker-a")

        self.assertEqual(finalized["status"], "failed")
        self.assertEqual(finalized["error"], "task plan step outcome requires recovery")
        self.assertIsNone(finalized["worker_id"])
        events = [event["event"] for event in self.store.events(task["id"])]
        self.assertIn("task_plan_step_worker_finalization_recovery_required", events)
        self.assertNotIn("cancellation_acknowledged", events)

    def test_finish_cancelled_quarantines_invalid_task_plan_checkpoint(self):
        plan = {
            "schema_version": 1,
            "steps": [{"id": "research", "title": "Research", "depends_on": []}],
        }
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        self.store.save_checkpoint(
            task["id"], "worker-a",
            {
                "schema_version": 1,
                "completed_step_ids": [],
                "pending_step_id": None,
                "working_state": {"task_plan_digest": "d" * 64},
            },
            expected_version=0,
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET digest=? WHERE task_id=?",
                ("0" * 64, task["id"]),
            )
        self.store.cancel(task["id"], requested_by="owner")

        finalized = self.store.finish_cancelled(task["id"], "worker-a")

        self.assertEqual(finalized["status"], "failed")
        self.assertEqual(
            finalized["error"], "task plan checkpoint integrity requires recovery"
        )
        self.assertIsNone(finalized["worker_id"])
        events = [event["event"] for event in self.store.events(task["id"])]
        self.assertIn("task_plan_checkpoint_invalid_worker_finalization", events)


    def test_deadline_heartbeat_preserves_pending_task_plan_recovery(self):
        import hashlib
        import json

        plan = {
            "schema_version": 1,
            "steps": [{"id": "research", "title": "Research", "depends_on": []}],
        }
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        canonical = json.dumps(
            plan, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        self.store.save_checkpoint(
            task["id"], "worker-a",
            {
                "schema_version": 1,
                "completed_step_ids": [],
                "pending_step_id": "research",
                "working_state": {
                    "task_plan_digest": hashlib.sha256(canonical).hexdigest(),
                    "task_plan_dispatch_nonce_sha256": "e" * 64,
                },
            },
            expected_version=0,
        )
        self.store.cancel(task["id"], requested_by="owner")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )

        expired = self.store.heartbeat(task["id"], "worker-a")

        self.assertEqual(expired["status"], "failed")
        self.assertEqual(expired["error"], "task plan step outcome requires recovery")
        events = [event["event"] for event in self.store.events(task["id"])]
        self.assertIn("task_plan_step_worker_deadline_expired", events)
        self.assertNotIn("cancellation_finalized", events)

    def test_deadline_heartbeat_quarantines_invalid_task_plan_checkpoint(self):
        plan = {
            "schema_version": 1,
            "steps": [{"id": "research", "title": "Research", "depends_on": []}],
        }
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        self.store.save_checkpoint(
            task["id"], "worker-a",
            {
                "schema_version": 1,
                "completed_step_ids": [],
                "pending_step_id": None,
                "working_state": {"task_plan_digest": "f" * 64},
            },
            expected_version=0,
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET digest=? WHERE task_id=?",
                ("1" * 64, task["id"]),
            )
            db.execute(
                "UPDATE agent_tasks SET deadline_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )

        expired = self.store.heartbeat(task["id"], "worker-a")

        self.assertEqual(expired["status"], "failed")
        self.assertEqual(
            expired["error"], "task plan checkpoint integrity requires recovery"
        )
        events = [event["event"] for event in self.store.events(task["id"])]
        self.assertIn("task_plan_checkpoint_invalid_worker_deadline_expired", events)


    def test_deadline_heartbeat_rejects_checkpoint_with_wrong_pinned_plan_digest(self):
        task_plan = {
            "schema_version": 1,
            "steps": [{"id": "research", "title": "Research", "depends_on": []}],
        }
        task = self.store.submit(
            "agent", {"task_plan": task_plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        # The checkpoint is structurally valid and its storage digest is valid,
        # but its immutable plan identity does not match the submitted plan.
        self.store.save_checkpoint(
            task["id"], "worker-a",
            {
                "schema_version": 1,
                "completed_step_ids": [],
                "pending_step_id": None,
                "working_state": {"task_plan_digest": "a" * 64},
            },
            expected_version=0,
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )

        expired = self.store.heartbeat(task["id"], "worker-a")

        self.assertEqual(expired["status"], "failed")
        self.assertEqual(
            expired["error"], "task plan checkpoint integrity requires recovery"
        )
        events = [event["event"] for event in self.store.events(task["id"])]
        self.assertIn("task_plan_checkpoint_invalid_worker_deadline_expired", events)

    def test_task_plan_retry_release_requires_exact_dispatch_capability(self):
        import hashlib
        import json

        plan = {"schema_version": 1, "steps": [
            {"id": "research", "title": "Research", "depends_on": []},
        ]}
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        claimed = self.store.claim_next("worker-a")
        self.assertEqual(claimed["id"], task["id"])
        initial = self.store.initialize_task_plan(task["id"], "worker-a", plan)
        nonce = "retry-capability-unique"
        pending = json.loads(json.dumps(initial["checkpoint"]))
        pending["pending_step_id"] = "research"
        pending["working_state"]["task_plan_dispatch_nonce_sha256"] = hashlib.sha256(
            nonce.encode("utf-8")
        ).hexdigest()
        encoded, digest = self.store._validate_checkpoint(pending)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET version=2,checkpoint_json=?,digest=? WHERE task_id=?",
                (encoded, digest, task["id"]),
            )

        with self.assertRaisesRegex(ValueError, "does not match the durable"):
            self.store.release_task_plan_step_for_retry(
                task["id"], "worker-a", "research",
                expected_version=2, dispatch_nonce="wrong-capability",
            )
        unchanged = self.store.get_checkpoint(task["id"], "worker-a")
        self.assertEqual(unchanged["version"], 2)
        self.assertEqual(unchanged["checkpoint"]["pending_step_id"], "research")

        released = self.store.release_task_plan_step_for_retry(
            task["id"], "worker-a", "research",
            expected_version=2, dispatch_nonce=nonce,
        )
        self.assertEqual(released["version"], 3)
        self.assertIsNone(released["checkpoint"]["pending_step_id"])
        self.assertNotIn(
            "task_plan_dispatch_nonce_sha256",
            released["checkpoint"]["working_state"],
        )
        events = self.store.events(task["id"])
        self.assertEqual(events[-1]["event"], "task_plan_step_retry_scheduled")
        self.assertEqual(events[-1]["details"]["version"], 3)

    def test_task_plan_retry_release_rejects_stale_checkpoint_version(self):
        import hashlib
        import json

        plan = {"schema_version": 1, "steps": [
            {"id": "research", "title": "Research", "depends_on": []},
        ]}
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
        )
        self.store.claim_next("worker-a")
        initial = self.store.initialize_task_plan(task["id"], "worker-a", plan)
        nonce = "retry-capability-stale"
        pending = json.loads(json.dumps(initial["checkpoint"]))
        pending["pending_step_id"] = "research"
        pending["working_state"]["task_plan_dispatch_nonce_sha256"] = hashlib.sha256(
            nonce.encode("utf-8")
        ).hexdigest()
        encoded, digest = self.store._validate_checkpoint(pending)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET version=2,checkpoint_json=?,digest=? WHERE task_id=?",
                (encoded, digest, task["id"]),
            )
        with self.assertRaisesRegex(ValueError, "checkpoint version conflict"):
            self.store.release_task_plan_step_for_retry(
                task["id"], "worker-a", "research",
                expected_version=1, dispatch_nonce=nonce,
            )
        checkpoint = self.store.get_checkpoint(task["id"], "worker-a")
        self.assertEqual(checkpoint["version"], 2)
        self.assertEqual(checkpoint["checkpoint"]["pending_step_id"], "research")


if __name__ == "__main__":
    unittest.main()
