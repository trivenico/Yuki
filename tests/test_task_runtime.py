import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from automation.task_runtime import TaskHandoff, TaskRuntime
from automation.execution_evidence_stager import StagedEvidenceDenied
from automation.workflow_store import WorkflowConflict, WorkflowRunStore, WorkflowTransitionError


class TaskRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "tasks.sqlite3"))
        self.grants = {"task:create", "task:read", "task:progress", "task:artifact",
                       "task:complete", "task:fail", "task:cancel", "task:retry", "task:list", "task:approve", "task:handoff", "task:handoff:accept", "task:handoff:dispatch", "task:handoff:deliver", "task:handoff:receive", "task:handoff:start", "task:handoff:execute", "task:handoff:complete", "task:handoff:fail", "task:handoff:execute:renew", "task:lease:renew"}
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (actor == "alice" and action in self.grants) or (actor == "supervisor" and action == "task:recover"),
            handoff_placement_verifier=lambda owner_id, task_id, payload: True,
            handoff_delivery_verifier=lambda owner_id, reservation, device_id: (
                owner_id == "alice" and device_id == "windows-primary"
                and reservation["data_scope"] == "local_only"
            ),
            handoff_recipient_verifier=lambda owner_id, item, device_id, worker_id: (
                owner_id == "alice" and device_id == "windows-primary"
                and item["target_worker"] == "research-specialist"
                and worker_id.startswith("specialist-worker-")
            ),
        )
        self.steps = [{"name": "review", "action": "emit", "argument": "inspect",
                       "requires_approval": False}]

    def test_dispatch_claims_require_owner_authorization_and_are_owner_scoped(self):
        task = self.create("dispatch-owner-scope")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            target_worker="research-specialist",
            objective="Dispatch only through the trusted owner boundary.",
            data_scope="local_only",
            expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        source = next(
            event for event in self.runtime.events(actor_id="alice", task_id=task.task_id)
            if event.kind == "task.handoff"
        )
        from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
        from automation.agent_catalog import AgentManifestStore
        from datetime import datetime, timezone
        catalog = AgentManifestStore(str(Path(self.tmp.name) / "dispatch-catalog.sqlite3"))
        now = datetime(2026, 12, 18, tzinfo=timezone.utc)
        manifest = {
            "agent_id": "research-specialist", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        }
        submitted = catalog.submit(owner_id="alice", manifest=manifest, now=now)
        approved = catalog.review(
            reviewer_id="reviewer", agent_id="research-specialist", version="1.0.0",
            expected_digest=submitted["digest"], approve=True, now=now,
        )
        registry = AgentActivationRegistry(
            str(Path(self.tmp.name) / "dispatch-activation.sqlite3"), catalog,
            {"research-specialist": TrustedHandlerBinding(
                lambda request: "ok", frozenset({"research"}), frozenset(),
            )},
        )
        registry.activate(
            actor_id="reviewer", agent_id="research-specialist", version="1.0.0",
            expected_digest=approved["digest"], now=now,
        )
        self.runtime.accept_handoff(
            actor_id="alice", task_id=task.task_id, handoff_sequence=source.sequence,
            expected_version=self.store.get(task.task_id).version,
            expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
            activation_registry=registry,
        )
        with self.assertRaises(PermissionError):
            self.runtime.claim_handoff_dispatches(actor_id="supervisor", claimant_id="dispatcher-a")
        dispatches = self.runtime.claim_handoff_dispatches(
            actor_id="alice", claimant_id="dispatcher-a",
        )
        self.assertEqual(len(dispatches), 1)
        dispatch = dispatches[0]
        bob_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: (
                actor == "bob" and action == "task:handoff:dispatch"
            ),
        )
        self.assertEqual(
            bob_runtime.claim_handoff_dispatches(
                actor_id="bob", claimant_id="dispatcher-bob",
            ),
            [],
        )
        self.assertIsNone(bob_runtime.renew_handoff_dispatch_claim(
            actor_id="bob", dispatch_id=dispatch["dispatch_id"],
            claimant_id="dispatcher-a", claim_token=dispatch["claim_token"],
        ))
        self.assertFalse(bob_runtime.release_handoff_dispatch_claim(
            actor_id="bob", dispatch_id=dispatch["dispatch_id"],
            claimant_id="dispatcher-a", claim_token=dispatch["claim_token"],
        ))
        self.assertEqual(dispatch["target_worker"], "research-specialist")
        self.assertEqual(dispatch["data_scope"], "local_only")
        self.assertTrue(self.runtime.renew_handoff_dispatch_claim(
            actor_id="alice", dispatch_id=dispatch["dispatch_id"],
            claimant_id="dispatcher-a", claim_token=dispatch["claim_token"],
        ))
        self.assertFalse(self.runtime.release_handoff_dispatch_claim(
            actor_id="alice", dispatch_id=dispatch["dispatch_id"],
            claimant_id="dispatcher-b", claim_token=dispatch["claim_token"],
        ))
        self.assertTrue(self.runtime.release_handoff_dispatch_claim(
            actor_id="alice", dispatch_id=dispatch["dispatch_id"],
            claimant_id="dispatcher-a", claim_token=dispatch["claim_token"],
        ))
        reclaimed = self.runtime.claim_handoff_dispatches(
            actor_id="alice", claimant_id="dispatcher-b",
        )
        self.assertEqual(reclaimed[0]["dispatch_id"], dispatch["dispatch_id"])
        denied_delivery_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: (
                actor == "alice" and action == "task:handoff:deliver"
            ),
            handoff_delivery_verifier=lambda owner_id, reservation, device_id: False,
        )
        with self.assertRaises(WorkflowTransitionError):
            denied_delivery_runtime.deliver_handoff_dispatch(
                actor_id="alice", dispatch_id=reclaimed[0]["dispatch_id"],
                claimant_id="dispatcher-b", claim_token=reclaimed[0]["claim_token"],
                recipient_device_id="unapproved-device", activation_registry=registry,
            )
        with self.store._connect() as db:
            inbox_count = db.execute(
                "SELECT COUNT(*) FROM task_handoff_inbox"
            ).fetchone()[0]
            reserved_state = db.execute(
                "SELECT state FROM task_handoff_outbox WHERE dispatch_id=?",
                (reclaimed[0]["dispatch_id"],),
            ).fetchone()["state"]
        self.assertEqual(inbox_count, 0)
        self.assertEqual(reserved_state, "reserved")
        denied_worker_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: (
                actor == "alice" and action == "task:handoff:deliver"
            ),
            handoff_delivery_verifier=lambda owner_id, reservation, device_id: True,
            handoff_recipient_verifier=lambda owner_id, reservation, device_id, worker_id: False,
        )
        with self.assertRaises(WorkflowTransitionError):
            denied_worker_runtime.deliver_handoff_dispatch(
                actor_id="alice", dispatch_id=reclaimed[0]["dispatch_id"],
                claimant_id="dispatcher-b", claim_token=reclaimed[0]["claim_token"],
                recipient_device_id="windows-primary", activation_registry=registry,
            )
        with self.store._connect() as db:
            self.assertEqual(
                db.execute(
                    "SELECT state FROM task_handoff_outbox WHERE dispatch_id=?",
                    (reclaimed[0]["dispatch_id"],),
                ).fetchone()["state"],
                "reserved",
            )
        receipt = self.runtime.deliver_handoff_dispatch(
            actor_id="alice", dispatch_id=reclaimed[0]["dispatch_id"],
            claimant_id="dispatcher-b", claim_token=reclaimed[0]["claim_token"],
            recipient_device_id="windows-primary", activation_registry=registry,
        )
        self.assertEqual(receipt["state"], "delivered")
        self.assertEqual(receipt["target_worker"], "research-specialist")
        replayed_receipt = self.runtime.deliver_handoff_dispatch(
            actor_id="alice", dispatch_id=reclaimed[0]["dispatch_id"],
            claimant_id="dispatcher-b", claim_token=reclaimed[0]["claim_token"],
            recipient_device_id="windows-primary", activation_registry=registry,
        )
        self.assertEqual(replayed_receipt, receipt)
        with self.store._connect() as db:
            inbox = db.execute(
                "SELECT dispatch_key, recipient_device_id, data_scope FROM task_handoff_inbox "
                "WHERE dispatch_key=?",
                (reclaimed[0]["dispatch_key"],),
            ).fetchone()
            outbox_state = db.execute(
                "SELECT state FROM task_handoff_outbox WHERE dispatch_id=?",
                (reclaimed[0]["dispatch_id"],),
            ).fetchone()["state"]
        self.assertEqual(inbox["recipient_device_id"], "windows-primary")
        self.assertEqual(inbox["data_scope"], "local_only")
        self.assertEqual(outbox_state, "delivered")
        missing_worker_verifier_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: (
                actor == "alice" and action == "task:handoff:receive"
            ),
            handoff_delivery_verifier=lambda owner_id, item, device_id: True,
        )
        with self.assertRaises(WorkflowTransitionError):
            missing_worker_verifier_runtime.claim_handoff_inbox(
                actor_id="alice", inbox_id=receipt["inbox_id"],
                recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
                activation_registry=registry,
            )
        denied_recipient_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: (
                actor == "alice" and action in self.grants
            ),
            handoff_delivery_verifier=lambda owner_id, item, device_id: True,
            handoff_recipient_verifier=lambda owner_id, item, device_id, worker_id: False,
        )
        with self.assertRaises(WorkflowTransitionError):
            denied_recipient_runtime.claim_handoff_inbox(
                actor_id="alice", inbox_id=receipt["inbox_id"],
                recipient_device_id="windows-primary", claimant_id="spoofed-worker",
                activation_registry=registry,
            )
        recipient_claim = self.runtime.claim_handoff_inbox(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            activation_registry=registry,
        )
        self.assertIsNotNone(recipient_claim)
        from datetime import datetime, timedelta, timezone
        handoff_deadline = datetime.now(timezone.utc) + timedelta(seconds=20)
        with self.store._connect() as db:
            inbox_row = db.execute(
                "SELECT handoff_payload_json FROM task_handoff_inbox WHERE inbox_id=?",
                (receipt["inbox_id"],),
            ).fetchone()
            bounded_payload = json.loads(inbox_row["handoff_payload_json"])
            bounded_payload["expires_at"] = handoff_deadline.isoformat()
            db.execute(
                "UPDATE task_handoff_inbox SET handoff_payload_json=? WHERE inbox_id=?",
                (json.dumps(bounded_payload), receipt["inbox_id"]),
            )
        renewed_until = self.runtime.renew_handoff_inbox_claim(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            claim_token=recipient_claim["claim_token"], activation_registry=registry,
            lease_seconds=90,
        )
        self.assertIsInstance(renewed_until, str)
        self.assertLessEqual(datetime.fromisoformat(renewed_until), handoff_deadline)
        self.assertIsNone(self.runtime.renew_handoff_inbox_claim(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            claim_token="x" * 48, activation_registry=registry,
        ))
        self.assertEqual(recipient_claim["recipient_state"], "claimed")
        self.assertEqual(recipient_claim["target_worker"], "research-specialist")
        self.assertEqual(recipient_claim["handoff_payload"]["data_scope"], "local_only")
        with self.assertRaises(WorkflowTransitionError):
            denied_recipient_runtime.acknowledge_handoff_start(
                actor_id="alice", inbox_id=receipt["inbox_id"],
                recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
                claim_token=recipient_claim["claim_token"], activation_registry=registry,
            )
        self.assertTrue(self.runtime.acknowledge_handoff_start(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            claim_token=recipient_claim["claim_token"], activation_registry=registry,
        ))
        self.assertIsNone(self.runtime.issue_handoff_execution_lease(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-2",
            activation_registry=registry,
        ))
        execution = self.runtime.issue_handoff_execution_lease(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            activation_registry=registry, lease_seconds=30,
        )
        self.assertIsNotNone(execution)
        self.assertEqual(len(execution["execution_token"]), 64)
        self.assertLessEqual(
            datetime.fromisoformat(execution["lease_expires_at"]), handoff_deadline,
        )
        with self.store._connect() as db:
            execution_row = db.execute(
                "SELECT execution_state, execution_token_hash, execution_claimant, "
                "execution_lease_expires_at FROM task_handoff_inbox WHERE inbox_id=?",
                (receipt["inbox_id"],),
            ).fetchone()
        self.assertEqual(execution_row["execution_state"], "active")
        self.assertEqual(
            execution_row["execution_token_hash"],
            hashlib.sha256(execution["execution_token"].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(execution_row["execution_claimant"], "specialist-worker-1")
        self.assertEqual(execution_row["execution_lease_expires_at"], execution["lease_expires_at"])
        self.assertIsNone(self.runtime.renew_handoff_execution_lease(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            execution_token="x" * 64, activation_registry=registry, lease_seconds=90,
        ))
        renewed_expiry = self.runtime.renew_handoff_execution_lease(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            execution_token=execution["execution_token"], activation_registry=registry,
            lease_seconds=90,
        )
        self.assertIsNotNone(renewed_expiry)
        self.assertGreater(
            datetime.fromisoformat(renewed_expiry),
            datetime.fromisoformat(execution["lease_expires_at"]),
        )
        self.assertLessEqual(datetime.fromisoformat(renewed_expiry), handoff_deadline)
        renewed_again = self.runtime.renew_handoff_execution_lease(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            execution_token=execution["execution_token"], activation_registry=registry,
            lease_seconds=5,
        )
        self.assertEqual(renewed_again, renewed_expiry)
        self.assertIsNone(self.runtime.issue_handoff_execution_lease(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            activation_registry=registry,
        ))
        self.assertFalse(self.runtime.record_handoff_execution_receipt(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            execution_token="x" * 64, outcome="succeeded",
            result_sha256="b" * 64, activation_registry=registry,
        ))
        self.assertTrue(self.runtime.record_handoff_execution_receipt(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            execution_token=execution["execution_token"], outcome="succeeded",
            result_sha256="b" * 64, activation_registry=registry,
        ))
        self.assertFalse(self.runtime.record_handoff_execution_receipt(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            execution_token=execution["execution_token"], outcome="succeeded",
            result_sha256="b" * 64, activation_registry=registry,
        ))
        with self.store._connect() as db:
            receipt_row = db.execute(
                "SELECT execution_state, execution_outcome, execution_result_sha256, "
                "execution_token_hash, execution_completed_at FROM task_handoff_inbox WHERE inbox_id=?",
                (receipt["inbox_id"],),
            ).fetchone()
        self.assertEqual(receipt_row["execution_state"], "succeeded")
        self.assertEqual(receipt_row["execution_outcome"], "succeeded")
        self.assertEqual(receipt_row["execution_result_sha256"], "b" * 64)
        self.assertIsNone(receipt_row["execution_token_hash"])
        self.assertIsNotNone(receipt_row["execution_completed_at"])
        self.assertFalse(self.runtime.acknowledge_handoff_start(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            claim_token=recipient_claim["claim_token"], activation_registry=registry,
        ))
        self.assertIsNone(self.runtime.claim_handoff_inbox(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="windows-primary", claimant_id="specialist-worker-2",
            activation_registry=registry,
        ))
        self.assertIsNone(self.runtime.claim_handoff_inbox(
            actor_id="alice", inbox_id=receipt["inbox_id"],
            recipient_device_id="other-device", claimant_id="specialist-worker-3",
            activation_registry=registry,
        ))
        with self.store._connect() as db:
            claim_row = db.execute(
                "SELECT recipient_state, claimed_by, claim_attempts FROM task_handoff_inbox "
                "WHERE inbox_id=?",
                (receipt["inbox_id"],),
            ).fetchone()
        self.assertEqual(claim_row["recipient_state"], "started")
        self.assertIsNone(claim_row["claimed_by"])
        self.assertEqual(claim_row["claim_attempts"], 1)

    def test_terminal_source_is_cancelled_before_recipient_claim(self):
        task = self.create("terminal-source-before-claim")
        owner_hash = self.store.owner_digest("alice")
        payload = json.dumps({
            "schema_version": 1,
            "expires_at": "2099-01-01T00:00:00+00:00",
            "target_worker": "research-specialist",
            "data_scope": "local_only",
        })
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET state='succeeded' WHERE run_id=?",
                (task.task_id,),
            )
            cursor = db.execute(
                "INSERT INTO task_handoff_inbox (dispatch_key, owner_hash, task_id, "
                "handoff_sequence, target_worker, recipient_device_id, data_scope, "
                "handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, delivered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("dispatch-terminal-before-claim", owner_hash, task.task_id, 1,
                 "research-specialist", "windows-primary", "local_only", payload,
                 "1.0.0", "a" * 64, "2026-12-18T00:00:00+00:00", "activation-2",
                 "2026-12-18T00:00:00+00:00"),
            )
            inbox_id = cursor.lastrowid

        self.assertIsNone(self.store.claim_handoff_inbox_item(
            owner_hash=owner_hash, inbox_id=inbox_id,
            recipient_device_id="windows-primary",
            claimant_id="specialist-worker-1",
        ))
        with self.store._connect() as db:
            row = db.execute(
                "SELECT recipient_state, claim_token FROM task_handoff_inbox WHERE inbox_id=?",
                (inbox_id,),
            ).fetchone()
        self.assertEqual(row["recipient_state"], "cancelled")
        self.assertIsNone(row["claim_token"])

        stale_token = "t" * 48
        with self.store._connect() as db:
            db.execute(
                "UPDATE task_handoff_inbox SET recipient_state='claimed', claimed_by=?, "
                "claim_token=?, claim_expires_at=? WHERE inbox_id=?",
                ("specialist-worker-1", stale_token, "2099-01-01T00:00:00+00:00", inbox_id),
            )
        self.assertIsNone(self.store.renew_handoff_inbox_claim(
            owner_hash=owner_hash, inbox_id=inbox_id,
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            claim_token=stale_token,
        ))
        with self.store._connect() as db:
            cancelled = db.execute(
                "SELECT recipient_state, claim_token FROM task_handoff_inbox WHERE inbox_id=?",
                (inbox_id,),
            ).fetchone()
        self.assertEqual(cancelled["recipient_state"], "cancelled")
        self.assertIsNone(cancelled["claim_token"])

    def test_expired_handoff_cancels_recipient_claim_during_renewal(self):
        task = self.create("expired-handoff-renewal")
        owner_hash = self.store.owner_digest("alice")
        payload = json.dumps({
            "schema_version": 1,
            "expires_at": "2000-01-01T00:00:00+00:00",
            "target_worker": "research-specialist",
            "data_scope": "local_only",
        })
        with self.store._connect() as db:
            cursor = db.execute(
                "INSERT INTO task_handoff_inbox (dispatch_key, owner_hash, task_id, "
                "handoff_sequence, target_worker, recipient_device_id, data_scope, "
                "handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, delivered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("dispatch-expired-renewal", owner_hash, task.task_id, 1,
                 "research-specialist", "windows-primary", "local_only", payload,
                 "1.0.0", "a" * 64, "2026-12-18T00:00:00+00:00", "activation-expired",
                 "2026-12-18T00:00:00+00:00"),
            )
            inbox_id = cursor.lastrowid
            db.execute(
                "UPDATE task_handoff_inbox SET recipient_state='claimed', claimed_by=?, "
                "claim_token=?, claim_expires_at=? WHERE inbox_id=?",
                ("specialist-worker-1", "e" * 48, "2099-01-01T00:00:00+00:00", inbox_id),
            )

        self.assertIsNone(self.store.renew_handoff_inbox_claim(
            owner_hash=owner_hash, inbox_id=inbox_id,
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            claim_token="e" * 48,
        ))
        with self.store._connect() as db:
            row = db.execute(
                "SELECT recipient_state, claim_token, claimed_by, claim_expires_at "
                "FROM task_handoff_inbox WHERE inbox_id=?",
                (inbox_id,),
            ).fetchone()
        self.assertEqual(row["recipient_state"], "cancelled")
        self.assertIsNone(row["claim_token"])
        self.assertIsNone(row["claimed_by"])
        self.assertIsNone(row["claim_expires_at"])

    def test_expired_started_handoff_cannot_issue_execution_lease(self):
        task = self.create("expired-execution-lease")
        owner_hash = self.store.owner_digest("alice")
        payload = json.dumps({
            "schema_version": 1,
            "expires_at": "2000-01-01T00:00:00+00:00",
            "target_worker": "research-specialist",
            "data_scope": "local_only",
        })
        with self.store._connect() as db:
            cursor = db.execute(
                "INSERT INTO task_handoff_inbox (dispatch_key, owner_hash, task_id, "
                "handoff_sequence, target_worker, recipient_device_id, data_scope, "
                "handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, delivered_at, recipient_state, started_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'started', ?)",
                ("dispatch-expired-execution", owner_hash, task.task_id, 1,
                 "research-specialist", "windows-primary", "local_only", payload,
                 "1.0.0", "a" * 64, "2026-12-18T00:00:00+00:00", "activation-expired-execution",
                 "2026-12-18T00:00:00+00:00", "specialist-worker-1"),
            )
            inbox_id = cursor.lastrowid

        self.assertIsNone(self.store.issue_handoff_execution_lease(
            owner_hash=owner_hash, inbox_id=inbox_id,
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
        ))
        with self.store._connect() as db:
            row = db.execute(
                "SELECT execution_state, execution_token_hash FROM task_handoff_inbox WHERE inbox_id=?",
                (inbox_id,),
            ).fetchone()
        self.assertEqual(row["execution_state"], "uncertain")
        self.assertIsNone(row["execution_token_hash"])

    def test_expired_execution_lease_becomes_uncertain_and_cannot_revive(self):
        task = self.create("expired-execution-lease-renewal")
        owner_hash = self.store.owner_digest("alice")
        token = "z" * 64
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        payload = json.dumps({
            "schema_version": 1,
            "expires_at": "2099-01-01T00:00:00+00:00",
            "target_worker": "research-specialist",
            "data_scope": "local_only",
        })
        with self.store._connect() as db:
            cursor = db.execute(
                "INSERT INTO task_handoff_inbox (dispatch_key, owner_hash, task_id, "
                "handoff_sequence, target_worker, recipient_device_id, data_scope, "
                "handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, delivered_at, recipient_state, "
                "started_by, execution_state, execution_token_hash, execution_claimant, "
                "execution_lease_expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'started', ?, 'active', ?, ?, ?)",
                ("dispatch-expired-execution-renewal", owner_hash, task.task_id, 1,
                 "research-specialist", "windows-primary", "local_only", payload,
                 "1.0.0", "a" * 64, "2026-12-18T00:00:00+00:00", "activation-expired-renewal",
                 "2026-12-18T00:00:00+00:00", "specialist-worker-1", token_hash,
                 "specialist-worker-1", "2000-01-01T00:00:00+00:00"),
            )
            inbox_id = cursor.lastrowid

        self.assertIsNone(self.store.renew_handoff_execution_lease(
            owner_hash=owner_hash, inbox_id=inbox_id,
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            execution_token=token, lease_seconds=90,
        ))
        with self.store._connect() as db:
            row = db.execute(
                "SELECT execution_state, execution_token_hash FROM task_handoff_inbox WHERE inbox_id=?",
                (inbox_id,),
            ).fetchone()
        self.assertEqual(row["execution_state"], "uncertain")
        self.assertIsNone(row["execution_token_hash"])
    def test_failure_execution_receipt_is_terminal_and_stores_only_digest(self):
        task = self.create("failure-execution-receipt")
        owner_hash = self.store.owner_digest("alice")
        token = "f" * 64
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        payload = json.dumps({
            "schema_version": 1,
            "expires_at": "2099-01-01T00:00:00+00:00",
            "target_worker": "research-specialist",
            "data_scope": "local_only",
        })
        with self.store._connect() as db:
            cursor = db.execute(
                "INSERT INTO task_handoff_inbox (dispatch_key, owner_hash, task_id, "
                "handoff_sequence, target_worker, recipient_device_id, data_scope, "
                "handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, delivered_at, recipient_state, "
                "started_by, execution_state, execution_token_hash, execution_claimant, "
                "execution_lease_expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'started', ?, 'active', ?, ?, ?)",
                ("dispatch-failure-receipt", owner_hash, task.task_id, 1,
                 "research-specialist", "windows-primary", "local_only", payload,
                 "1.0.0", "a" * 64, "2026-12-18T00:00:00+00:00", "activation-failure-receipt",
                 "2026-12-18T00:00:00+00:00", "specialist-worker-1", token_hash,
                 "specialist-worker-1", "2098-12-31T23:59:00+00:00"),
            )
            inbox_id = cursor.lastrowid

        self.assertTrue(self.store.record_handoff_execution_receipt(
            owner_hash=owner_hash, inbox_id=inbox_id,
            recipient_device_id="windows-primary", claimant_id="specialist-worker-1",
            execution_token=token, outcome="failed", result_sha256="c" * 64,
        ))
        with self.store._connect() as db:
            row = db.execute(
                "SELECT execution_state, execution_outcome, execution_result_sha256, "
                "execution_token_hash FROM task_handoff_inbox WHERE inbox_id=?",
                (inbox_id,),
            ).fetchone()
        self.assertEqual(row["execution_state"], "failed")
        self.assertEqual(row["execution_outcome"], "failed")
        self.assertEqual(row["execution_result_sha256"], "c" * 64)
        self.assertIsNone(row["execution_token_hash"])
    def test_terminal_source_cancels_claimed_recipient_inbox(self):
        task = self.create("terminal-source-inbox")
        owner_hash = self.store.owner_digest("alice")
        payload = json.dumps({
            "schema_version": 1,
            "expires_at": "2099-01-01T00:00:00+00:00",
            "target_worker": "research-specialist",
            "data_scope": "local_only",
        })
        with self.store._connect() as db:
            cursor = db.execute(
                "INSERT INTO task_handoff_inbox (dispatch_key, owner_hash, task_id, "
                "handoff_sequence, target_worker, recipient_device_id, data_scope, "
                "handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, delivered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("dispatch-terminal-source", owner_hash, task.task_id, 1,
                 "research-specialist", "windows-primary", "local_only", payload,
                 "1.0.0", "a" * 64, "2026-12-18T00:00:00+00:00", "activation-1",
                 "2026-12-18T00:00:00+00:00"),
            )
            inbox_id = cursor.lastrowid

        claimed = self.store.claim_handoff_inbox_item(
            owner_hash=owner_hash, inbox_id=inbox_id,
            recipient_device_id="windows-primary",
            claimant_id="specialist-worker-1",
        )
        self.assertIsNotNone(claimed)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET state='succeeded' WHERE run_id=?",
                (task.task_id,),
            )

        self.assertFalse(self.store.acknowledge_handoff_inbox_start(
            owner_hash=owner_hash, inbox_id=inbox_id,
            recipient_device_id="windows-primary",
            claimant_id="specialist-worker-1",
            claim_token=claimed["claim_token"],
        ))
        with self.store._connect() as db:
            row = db.execute(
                "SELECT recipient_state, claim_token, claimed_by, claim_expires_at "
                "FROM task_handoff_inbox WHERE inbox_id=?",
                (inbox_id,),
            ).fetchone()
        self.assertEqual(row["recipient_state"], "cancelled")
        self.assertIsNone(row["claim_token"])
        self.assertIsNone(row["claimed_by"])
        self.assertIsNone(row["claim_expires_at"])

    def test_terminal_source_is_cancelled_before_dispatcher_claim(self):
        task = self.create("terminal-source-before-dispatch-claim")
        owner_hash = self.store.owner_digest("alice")
        payload = json.dumps({
            "schema_version": 1,
            "expires_at": "2099-01-01T00:00:00+00:00",
            "target_worker": "research-specialist",
            "objective": "Inspect the approved task.",
            "data_scope": "local_only",
        })
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET state='succeeded' WHERE run_id=?",
                (task.task_id,),
            )
            db.execute(
                "INSERT INTO task_handoff_outbox (task_id, handoff_sequence, owner_hash, "
                "dispatch_key, target_worker, data_scope, handoff_payload_json, "
                "activation_version, activation_digest, activation_activated_at, "
                "activation_id, state, created_at, updated_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?)",
                (task.task_id, 1, owner_hash, "dispatch-terminal-before-claim",
                 "research-specialist", "local_only", payload, "1.0.0", "a" * 64,
                 "2026-12-18T00:00:00+00:00", "activation-terminal",
                 "2026-12-18T00:00:00+00:00", "2026-12-18T00:00:00+00:00",
                 "2099-01-01T00:00:00+00:00"),
            )

        self.assertEqual(self.store.claim_reserved_handoff_dispatches(
            owner_hash=owner_hash, claimant_id="dispatcher-a",
        ), [])
        with self.store._connect() as db:
            row = db.execute(
                "SELECT state, claim_token, claimed_by FROM task_handoff_outbox "
                "WHERE dispatch_key=?",
                ("dispatch-terminal-before-claim",),
            ).fetchone()
        self.assertEqual(row["state"], "cancelled")
        self.assertIsNone(row["claim_token"])
        self.assertIsNone(row["claimed_by"])

    def test_terminal_source_cancels_dispatch_claim_at_delivery(self):
        task = self.create("terminal-source-delivery")
        owner_hash = self.store.owner_digest("alice")
        payload = json.dumps({
            "schema_version": 1,
            "expires_at": "2099-01-01T00:00:00+00:00",
            "target_worker": "research-specialist",
            "objective": "Inspect the approved task.",
            "data_scope": "local_only",
        })
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET state='succeeded' WHERE run_id=?",
                (task.task_id,),
            )
            db.execute(
                "INSERT INTO task_handoff_outbox (task_id, handoff_sequence, owner_hash, "
                "dispatch_key, target_worker, data_scope, handoff_payload_json, "
                "activation_version, activation_digest, activation_activated_at, "
                "activation_id, state, created_at, updated_at, claim_token, claimed_by, "
                "claim_expires_at, claim_attempts, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?, ?, ?, 1, ?)",
                (task.task_id, 1, owner_hash, "dispatch-terminal-delivery",
                 "research-specialist", "local_only", payload, "1.0.0", "a" * 64,
                 "2026-12-18T00:00:00+00:00", "activation-terminal",
                 "2026-12-18T00:00:00+00:00", "2026-12-18T00:00:00+00:00",
                 "t" * 48, "dispatcher-a", "2099-01-01T00:00:00+00:00",
                 "2099-01-01T00:00:00+00:00"),
            )
            dispatch_id = db.execute(
                "SELECT dispatch_id FROM task_handoff_outbox WHERE dispatch_key=?",
                ("dispatch-terminal-delivery",),
            ).fetchone()["dispatch_id"]

        with self.assertRaises(WorkflowTransitionError):
            self.store.deliver_handoff_dispatch(
                owner_hash=owner_hash, dispatch_id=dispatch_id,
                claimant_id="dispatcher-a", claim_token="t" * 48,
                recipient_device_id="windows-primary",
            )
        with self.store._connect() as db:
            row = db.execute(
                "SELECT state, claim_token, claimed_by, claim_expires_at "
                "FROM task_handoff_outbox WHERE dispatch_id=?",
                (dispatch_id,),
            ).fetchone()
        self.assertEqual(row["state"], "cancelled")
        self.assertIsNone(row["claim_token"])
        self.assertIsNone(row["claimed_by"])
        self.assertIsNone(row["claim_expires_at"])

    def create(self, key="task-1"):
        return self.runtime.enqueue(actor_id="alice", idempotency_key=key,
                                    name="test-task", steps=self.steps)

    def claim(self, task):
        return self.store.claim_next(worker_id="worker-a")

    def test_enqueue_is_idempotent_and_event_is_persisted(self):
        first = self.create()
        second = self.create()
        self.assertEqual(first.task_id, second.task_id)
        events = self.runtime.events(actor_id="alice", task_id=first.task_id)
        self.assertEqual([e.kind for e in events], ["task.created"])
        self.assertEqual(events[0].payload["step_count"], 1)

    def test_task_reads_lists_and_worker_claims_are_owner_scoped(self):
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                (actor in {"alice", "bob"} and action in self.grants)
                or (actor == "worker-service" and action == "task:recover")
            ),
        )
        alice_task = runtime.enqueue(
            actor_id="alice", idempotency_key="same-owner-key",
            name="agent-research-alice",
            steps=self.steps,
        )
        bob_task = runtime.enqueue(
            actor_id="bob", idempotency_key="same-owner-key",
            name="agent-research-bob",
            steps=self.steps,
        )
        alice_duplicate = runtime.enqueue(
            actor_id="alice", idempotency_key="same-owner-key",
            name="agent-research-alice",
            steps=self.steps,
        )
        self.assertEqual(alice_duplicate.task_id, alice_task.task_id)
        self.assertNotEqual(alice_task.task_id, bob_task.task_id)

        self.assertEqual(
            [item.task_id for item in runtime.list_tasks(actor_id="alice")],
            [alice_task.task_id],
        )
        self.assertEqual(
            [item.task_id for item in runtime.list_tasks(actor_id="bob")],
            [bob_task.task_id],
        )
        with self.assertRaises(KeyError):
            runtime.get(actor_id="alice", task_id=bob_task.task_id)
        with self.assertRaises(KeyError):
            runtime.events(actor_id="alice", task_id=bob_task.task_id)

        claimed = self.store.claim_next(worker_id="worker-bob", owner_id="bob")
        self.assertEqual(claimed.run_id, bob_task.task_id)
        claimed = self.store.claim_next(worker_id="worker-alice", owner_id="alice")
        self.assertEqual(claimed.run_id, alice_task.task_id)

        # sqlite3.Connection's context manager commits but does not close the handle.
        # Explicitly close it so Windows can remove TemporaryDirectory during cleanup.
        with closing(sqlite3.connect(self.store.database_path)) as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id IN (?, ?)",
                ("2000-01-01T00:00:00+00:00", bob_task.task_id, alice_task.task_id),
            )
            db.commit()
        recovered = runtime.recover_expired(
            actor_id="worker-service", owner_id="alice",
        )
        self.assertEqual([item.task_id for item in recovered], [alice_task.task_id])
        self.assertEqual(self.store.get(alice_task.task_id).state, "interrupted")
        self.assertEqual(self.store.get(bob_task.task_id).state, "running")

    def test_task_listing_requires_separate_capability_and_is_bounded(self):
        first = self.create("list-first")
        second = self.create("list-second")
        listed = self.runtime.list_tasks(actor_id="alice", limit=1)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].task_id, second.task_id)
        with self.assertRaises(PermissionError):
            self.runtime.list_tasks(actor_id="supervisor")
        with self.assertRaises(ValueError):
            self.runtime.list_tasks(actor_id="alice", limit=101)
        with self.assertRaises(ValueError):
            self.runtime.list_tasks(actor_id="alice", state="unknown")

    def test_redacted_dashboard_summaries_exclude_task_payloads(self):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="dashboard-private",
            name="private-review",
            steps=[{"name": "review", "action": "emit",
                    "argument": "private customer data",
                    "requires_approval": False}],
        )
        summaries = self.runtime.list_task_summaries(actor_id="alice", state="queued", limit=10)
        summary = next(item for item in summaries if item.task_id == task.task_id)
        self.assertEqual(summary.name, "private-review")
        self.assertEqual(summary.state, "queued")
        self.assertFalse(hasattr(summary, "steps"))
        self.assertFalse(hasattr(summary, "result"))
        with self.assertRaises(PermissionError):
            self.runtime.list_task_summaries(actor_id="supervisor")

    def test_versioned_handoff_is_owner_scoped_lease_bound_and_persisted(self):
        task = self.create("handoff-event")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            target_worker="research-specialist",
            objective="Verify the supplied design assumptions.",
            data_scope="local_only",
            context_refs=("conversation:42", "artifact:sha256:abc"),
            constraints=("Do not upload source material.",),
            expires_at="2099-01-01T00:00:00+00:00",
        )
        updated = self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        self.assertEqual(updated.version, claimed.version + 1)
        event = self.runtime.events(actor_id="alice", task_id=task.task_id)[-1]
        self.assertEqual(event.kind, "task.handoff")
        self.assertEqual(event.payload["schema_version"], 1)
        self.assertEqual(event.payload["target_worker"], "research-specialist")
        self.assertEqual(event.payload["data_scope"], "local_only")
        self.assertEqual(event.payload["context_refs"], ["conversation:42", "artifact:sha256:abc"])

    def test_handoff_acceptance_requires_active_manifest_and_is_one_time(self):
        from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
        from automation.agent_catalog import AgentManifestStore
        root = Path(self.tmp.name)
        catalog = AgentManifestStore(str(root / "agent-catalog.sqlite3"))
        now = __import__("datetime").datetime(2026, 12, 18, tzinfo=__import__("datetime").timezone.utc)
        manifest = {
            "agent_id": "research-specialist", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        }
        submitted = catalog.submit(owner_id="alice", manifest=manifest, now=now)
        approved = catalog.review(
            reviewer_id="reviewer", agent_id="research-specialist", version="1.0.0",
            expected_digest=submitted["digest"], approve=True, now=now,
        )
        registry = AgentActivationRegistry(
            str(root / "agent-activation.sqlite3"), catalog,
            {"research-specialist": TrustedHandlerBinding(
                lambda request: "ok", frozenset({"research"}), frozenset(),
            )},
        )
        registry.activate(
            actor_id="reviewer", agent_id="research-specialist", version="1.0.0",
            expected_digest=approved["digest"], now=now,
        )
        task = self.create("handoff-accept-once")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "research-specialist", "Research the approved topic.", "local_only",
            expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        events = self.runtime.events(actor_id="alice", task_id=task.task_id)
        handoff_event = next(event for event in events if event.kind == "task.handoff")
        accepted, binding = self.runtime.accept_handoff(
            actor_id="alice", task_id=task.task_id, handoff_sequence=handoff_event.sequence,
            expected_version=self.store.get(task.task_id).version,
            expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
            activation_registry=registry,
        )
        self.assertEqual(binding.handler("query"), "ok")
        self.assertEqual(accepted.version, self.store.get(task.task_id).version)
        accepted_event = next(
            event for event in self.runtime.events(actor_id="alice", task_id=task.task_id)
            if event.kind == "task.handoff.accepted"
        )
        self.assertEqual(accepted_event.payload["activation_version"], "1.0.0")
        self.assertEqual(accepted_event.payload["activation_digest"], approved["digest"])
        self.assertRegex(accepted_event.payload["activation_id"], r"^[a-f0-9]{32}$")
        self.assertEqual(accepted_event.payload["activation_activated_at"], now.isoformat())
        with self.store._connect() as db:
            fence = db.execute(
                "SELECT handoff_sequence FROM task_handoff_acceptances WHERE task_id=?",
                (task.task_id,),
            ).fetchone()
        self.assertEqual(fence["handoff_sequence"], handoff_event.sequence)
        with self.store._connect() as db:
            owner_row = db.execute(
                "SELECT owner_hash FROM workflow_runs WHERE run_id=?", (task.task_id,)
            ).fetchone()
        reservations = self.store.list_reserved_handoff_dispatches(
            owner_hash=owner_row["owner_hash"]
        )
        self.assertEqual(len(reservations), 1)
        reservation = reservations[0]
        self.assertEqual(reservation["task_id"], task.task_id)
        self.assertEqual(reservation["handoff_sequence"], handoff_event.sequence)
        self.assertEqual(reservation["target_worker"], "research-specialist")
        self.assertEqual(reservation["data_scope"], "local_only")
        self.assertEqual(reservation["handoff_payload"]["objective"], "Research the approved topic.")
        self.assertEqual(reservation["activation_id"], accepted_event.payload["activation_id"])
        self.assertEqual(reservation["state"], "reserved")
        claims = self.store.claim_reserved_handoff_dispatches(
            owner_hash=owner_row["owner_hash"], claimant_id="dispatcher-a", lease_seconds=30
        )
        self.assertEqual(len(claims), 1)
        claim = claims[0]
        self.assertEqual(claim["dispatch_id"], reservation["dispatch_id"])
        self.assertEqual(claim["claim_attempts"], 1)
        self.assertTrue(claim["claim_token"])
        renewed_expiry = self.store.renew_handoff_dispatch_claim(
            dispatch_id=claim["dispatch_id"], claimant_id="dispatcher-a",
            claim_token=claim["claim_token"], lease_seconds=45,
        )
        self.assertIsInstance(renewed_expiry, str)
        self.assertIsNone(self.store.renew_handoff_dispatch_claim(
            dispatch_id=claim["dispatch_id"], claimant_id="dispatcher-b",
            claim_token=claim["claim_token"],
        ))
        self.assertEqual(
            self.store.claim_reserved_handoff_dispatches(
                owner_hash=owner_row["owner_hash"], claimant_id="dispatcher-b"
            ),
            [],
        )
        self.assertFalse(self.store.release_handoff_dispatch_claim(
            dispatch_id=claim["dispatch_id"], claimant_id="dispatcher-b",
            claim_token=claim["claim_token"],
        ))
        self.assertTrue(self.store.release_handoff_dispatch_claim(
            dispatch_id=claim["dispatch_id"], claimant_id="dispatcher-a",
            claim_token=claim["claim_token"],
        ))
        reclaimed = self.store.claim_reserved_handoff_dispatches(
            owner_hash=owner_row["owner_hash"], claimant_id="dispatcher-b"
        )
        self.assertEqual(len(reclaimed), 1)
        self.assertEqual(reclaimed[0]["claim_attempts"], 2)
        self.assertNotEqual(reclaimed[0]["claim_token"], claim["claim_token"])
        with self.store._connect() as db:
            db.execute(
                "UPDATE task_handoff_outbox SET claim_expires_at=? WHERE dispatch_id=?",
                ("2000-01-01T00:00:00+00:00", reclaimed[0]["dispatch_id"]),
            )
        self.assertIsNone(self.store.renew_handoff_dispatch_claim(
            dispatch_id=reclaimed[0]["dispatch_id"], claimant_id="dispatcher-b",
            claim_token=reclaimed[0]["claim_token"],
        ))
        expired_reclaim = self.store.claim_reserved_handoff_dispatches(
            owner_hash=owner_row["owner_hash"], claimant_id="dispatcher-c"
        )
        self.assertEqual(len(expired_reclaim), 1)
        self.assertEqual(expired_reclaim[0]["claim_attempts"], 3)
        self.assertNotEqual(expired_reclaim[0]["claim_token"], reclaimed[0]["claim_token"])
        self.assertFalse(self.store.release_handoff_dispatch_claim(
            dispatch_id=expired_reclaim[0]["dispatch_id"],
            claimant_id="dispatcher-b",
            claim_token=reclaimed[0]["claim_token"],
        ))
        with self.assertRaises(ValueError):
            self.store.claim_reserved_handoff_dispatches(
                owner_hash=owner_row["owner_hash"], claimant_id="dispatcher-b",
                lease_seconds=301,
            )
        self.assertEqual(
            self.store.claim_reserved_handoff_dispatches(
                owner_hash="f" * 64, claimant_id="other-owner"
            ),
            [],
        )
        self.assertEqual(
            self.store.release_handoff_dispatch_claim(
                dispatch_id=claim["dispatch_id"], claimant_id="dispatcher-a",
                claim_token=claim["claim_token"],
            ),
            False,
        )
        self.assertEqual(
            self.store.list_reserved_handoff_dispatches(owner_hash=owner_row["owner_hash"])[0]["state"],
            "reserved",
        )
        self.assertEqual(
            self.store.list_reserved_handoff_dispatches(owner_hash=owner_row["owner_hash"])[0]["dispatch_key"],
            __import__("hashlib").sha256(
                (task.task_id + ":" + str(handoff_event.sequence)).encode("utf-8")
            ).hexdigest(),
        )
        self.assertEqual(reservation["expires_at"], "2099-01-01T00:00:00+00:00")
        self.assertTrue(self.store.release_handoff_dispatch_claim(
            dispatch_id=expired_reclaim[0]["dispatch_id"],
            claimant_id="dispatcher-c",
            claim_token=expired_reclaim[0]["claim_token"],
        ))
        with self.store._connect() as db:
            db.execute(
                "UPDATE task_handoff_outbox SET expires_at=? WHERE dispatch_id=?",
                ("2000-01-01T00:00:00+00:00", reservation["dispatch_id"]),
            )
        self.assertEqual(
            self.store.claim_reserved_handoff_dispatches(
                owner_hash=owner_row["owner_hash"], claimant_id="dispatcher-d"
            ),
            [],
        )
        with self.store._connect() as db:
            expiry_row = db.execute(
                "SELECT state, claim_token FROM task_handoff_outbox WHERE dispatch_id=?",
                (reservation["dispatch_id"],),
            ).fetchone()
        self.assertEqual(expiry_row["state"], "cancelled")
        self.assertIsNone(expiry_row["claim_token"])
        with self.assertRaises(ValueError):
            self.store.list_reserved_handoff_dispatches(owner_hash="invalid")
        with self.assertRaises(WorkflowConflict):
            self.runtime.accept_handoff(
                actor_id="alice", task_id=task.task_id, handoff_sequence=handoff_event.sequence,
                expected_version=self.store.get(task.task_id).version,
                expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
                activation_registry=registry,
            )


    def test_accept_handoff_rejects_malformed_expiry_as_transition_error(self):
        from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
        from automation.agent_catalog import AgentManifestStore
        import json

        root = Path(self.tmp.name)
        catalog = AgentManifestStore(str(root / "malformed-expiry-catalog.sqlite3"))
        now = __import__("datetime").datetime(2026, 12, 18, tzinfo=__import__("datetime").timezone.utc)
        manifest = {
            "agent_id": "research-specialist", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        }
        submitted = catalog.submit(owner_id="alice", manifest=manifest, now=now)
        approved = catalog.review(
            reviewer_id="reviewer", agent_id="research-specialist", version="1.0.0",
            expected_digest=submitted["digest"], approve=True, now=now,
        )
        registry = AgentActivationRegistry(
            str(root / "malformed-expiry-activation.sqlite3"), catalog,
            {"research-specialist": TrustedHandlerBinding(
                lambda request: "ok", frozenset({"research"}), frozenset(),
            )},
        )
        registry.activate(
            actor_id="reviewer", agent_id="research-specialist", version="1.0.0",
            expected_digest=approved["digest"], now=now,
        )
        task = self.create("handoff-malformed-expiry")
        claimed = self.store.claim_next(worker_id="worker-a")
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
            handoff=TaskHandoff(
                "research-specialist", "Validate malformed expiry.", "local_only",
                expires_at="2099-01-01T00:00:00+00:00",
            ),
        )
        source = next(
            event for event in self.runtime.events(actor_id="alice", task_id=task.task_id)
            if event.kind == "task.handoff"
        )
        with self.store._connect() as db:
            row = db.execute(
                "SELECT payload_json FROM task_events WHERE task_id=? AND sequence=?",
                (task.task_id, source.sequence),
            ).fetchone()
            payload = json.loads(row["payload_json"])
            payload["expires_at"] = "not-a-timestamp"
            db.execute(
                "UPDATE task_events SET payload_json=? WHERE task_id=? AND sequence=?",
                (json.dumps(payload), task.task_id, source.sequence),
            )
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.accept_handoff(
                actor_id="alice", task_id=task.task_id, handoff_sequence=source.sequence,
                expected_version=self.store.get(task.task_id).version,
                expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
                activation_registry=registry,
            )
        self.assertFalse(any(
            event.kind == "task.handoff.accepted"
            for event in self.runtime.events(actor_id="alice", task_id=task.task_id)
        ))

    def test_store_rechecks_handoff_expiry_inside_acceptance_transaction(self):
        task = self.create("handoff-expiry-transaction")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "research-specialist", "Do not accept after expiry.",
            "local_only", expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        source = next(
            item for item in self.runtime.events(actor_id="alice", task_id=task.task_id)
            if item.kind == "task.handoff"
        )
        with self.store._connect() as db:
            row = db.execute(
                "SELECT payload_json FROM task_events WHERE task_id=? AND sequence=?",
                (task.task_id, source.sequence),
            ).fetchone()
            import json
            expired_payload = json.loads(row["payload_json"])
            expired_payload["expires_at"] = "2000-01-01T00:00:00+00:00"
            db.execute(
                "UPDATE task_events SET payload_json=? WHERE task_id=? AND sequence=?",
                (json.dumps(expired_payload), task.task_id, source.sequence),
            )

        current = self.store.get(task.task_id)
        with self.assertRaises(WorkflowTransitionError):
            self.store.append_task_event(
                task.task_id, kind="task.handoff.accepted", actor_id="alice",
                payload={
                    "handoff_sequence": source.sequence,
                    "target_worker": "research-specialist",
                },
                expected_version=current.version,
                expected_lease_owner="worker-a",
                expected_lease_generation=claimed.lease_generation,
                unique_handoff_sequence=source.sequence,
            )
        self.assertEqual(self.store.get(task.task_id).version, current.version)
        with self.store._connect() as db:
            acceptance = db.execute(
                "SELECT 1 FROM task_handoff_acceptances WHERE task_id=? AND handoff_sequence=?",
                (task.task_id, source.sequence),
            ).fetchone()
        self.assertIsNone(acceptance)

    def test_store_rejects_acceptance_event_without_durable_fence(self):
        task = self.create("handoff-acceptance-fence-required")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "research-specialist", "Acceptance must always use the one-time fence.",
            "local_only", expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        event = next(
            item for item in self.runtime.events(actor_id="alice", task_id=task.task_id)
            if item.kind == "task.handoff"
        )
        current_version = self.store.get(task.task_id).version
        with self.assertRaises(WorkflowTransitionError):
            self.store.append_task_event(
                task.task_id, kind="task.handoff.accepted", actor_id="alice",
                payload={
                    "handoff_sequence": event.sequence,
                    "target_worker": "research-specialist",
                },
                expected_version=current_version,
                expected_lease_owner="worker-a",
                expected_lease_generation=claimed.lease_generation,
            )
        self.assertEqual(self.store.get(task.task_id).version, current_version)
        with self.store._connect() as db:
            fence = db.execute(
                "SELECT 1 FROM task_handoff_acceptances WHERE task_id=?",
                (task.task_id,),
            ).fetchone()
        self.assertIsNone(fence)

    def test_store_rejects_acceptance_without_current_worker_lease_binding(self):
        task = self.create("handoff-acceptance-lease-binding")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "research-specialist", "Acceptance must be tied to the live worker lease.",
            "local_only", expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        event = next(
            item for item in self.runtime.events(actor_id="alice", task_id=task.task_id)
            if item.kind == "task.handoff"
        )
        current_version = self.store.get(task.task_id).version
        for lease_owner, lease_generation in (
            (None, claimed.lease_generation),
            ("worker-a", None),
        ):
            with self.assertRaises(WorkflowTransitionError):
                self.store.append_task_event(
                    task.task_id, kind="task.handoff.accepted", actor_id="alice",
                    payload={
                        "handoff_sequence": event.sequence,
                        "target_worker": "research-specialist",
                    },
                    expected_version=current_version,
                    expected_lease_owner=lease_owner,
                    expected_lease_generation=lease_generation,
                    unique_handoff_sequence=event.sequence,
                )
            self.assertEqual(self.store.get(task.task_id).version, current_version)
        with self.store._connect() as db:
            fence = db.execute(
                "SELECT 1 FROM task_handoff_acceptances WHERE task_id=?",
                (task.task_id,),
            ).fetchone()
        self.assertIsNone(fence)

    def test_store_rejects_acceptance_payload_not_bound_to_source_handoff(self):
        task = self.create("handoff-acceptance-payload-binding")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "research-specialist", "Preserve the persisted target binding.",
            "local_only", expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        event = next(
            item for item in self.runtime.events(actor_id="alice", task_id=task.task_id)
            if item.kind == "task.handoff"
        )
        current_version = self.store.get(task.task_id).version
        with self.assertRaises(WorkflowTransitionError):
            self.store.append_task_event(
                task.task_id, kind="task.handoff.accepted", actor_id="alice",
                payload={
                    "handoff_sequence": event.sequence,
                    "target_worker": "attacker-controlled-worker",
                },
                expected_version=current_version,
                expected_lease_owner="worker-a",
                expected_lease_generation=claimed.lease_generation,
                unique_handoff_sequence=event.sequence,
            )
        self.assertEqual(self.store.get(task.task_id).version, current_version)
        with self.store._connect() as db:
            fence = db.execute(
                "SELECT 1 FROM task_handoff_acceptances WHERE task_id=?",
                (task.task_id,),
            ).fetchone()
        self.assertIsNone(fence)

    def test_handoff_acceptance_fails_closed_when_placement_is_denied(self):
        from automation.agent_activation import AgentActivationRegistry
        from automation.agent_catalog import AgentManifestStore
        root = Path(self.tmp.name)
        catalog = AgentManifestStore(str(root / "placement-catalog.sqlite3"))
        registry = AgentActivationRegistry(str(root / "placement-activation.sqlite3"), catalog, {})
        task = self.create("handoff-placement-denied")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "research-specialist", "Keep this data on its permitted execution surface.",
            "local_only", expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        event = next(item for item in self.runtime.events(actor_id="alice", task_id=task.task_id)
                     if item.kind == "task.handoff")
        denied_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task_id: actor == "alice" and action in self.grants,
            handoff_placement_verifier=lambda owner_id, task_id, payload: False,
        )
        with self.assertRaises(WorkflowTransitionError):
            denied_runtime.accept_handoff(
                actor_id="alice", task_id=task.task_id, handoff_sequence=event.sequence,
                expected_version=self.store.get(task.task_id).version,
                expected_lease_generation=claimed.lease_generation,
                worker_id="worker-a", activation_registry=registry,
            )
        self.assertEqual(self.store.get(task.task_id).version, claimed.version + 1)
        with self.store._connect() as db:
            fence = db.execute(
                "SELECT 1 FROM task_handoff_acceptances WHERE task_id=?",
                (task.task_id,),
            ).fetchone()
        self.assertIsNone(fence)

    def test_handoff_acceptance_fails_closed_without_trusted_placement_verifier(self):
        from automation.agent_activation import AgentActivationRegistry
        from automation.agent_catalog import AgentManifestStore
        root = Path(self.tmp.name)
        catalog = AgentManifestStore(str(root / "missing-placement-catalog.sqlite3"))
        registry = AgentActivationRegistry(str(root / "missing-placement-activation.sqlite3"), catalog, {})
        task = self.create("handoff-placement-verifier-required")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "research-specialist", "Do not accept without trusted placement evidence.",
            "local_only", expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        event = next(item for item in self.runtime.events(actor_id="alice", task_id=task.task_id)
                     if item.kind == "task.handoff")
        runtimes = (
            TaskRuntime(
                self.store,
                authorize=lambda actor, action, task_id: actor == "alice" and action in self.grants,
            ),
            TaskRuntime(
                self.store,
                authorize=lambda actor, action, task_id: actor == "alice" and action in self.grants,
                handoff_placement_verifier=lambda owner_id, task_id, payload: (_ for _ in ()).throw(
                    RuntimeError("placement authority unavailable")
                ),
            ),
        )
        for runtime in runtimes:
            with self.subTest(verifier=runtime.handoff_placement_verifier), self.assertRaises(
                WorkflowTransitionError
            ):
                runtime.accept_handoff(
                    actor_id="alice", task_id=task.task_id, handoff_sequence=event.sequence,
                    expected_version=self.store.get(task.task_id).version,
                    expected_lease_generation=claimed.lease_generation,
                    worker_id="worker-a", activation_registry=registry,
                )
            self.assertEqual(self.store.get(task.task_id).version, claimed.version + 1)
            with self.store._connect() as db:
                fence = db.execute(
                    "SELECT 1 FROM task_handoff_acceptances WHERE task_id=?",
                    (task.task_id,),
                ).fetchone()
            self.assertIsNone(fence)

    def test_handoff_acceptance_rejects_unapproved_or_inactive_target(self):
        from automation.agent_activation import AgentActivationRegistry
        from automation.agent_catalog import AgentManifestStore
        root = Path(self.tmp.name)
        catalog = AgentManifestStore(str(root / "empty-agent-catalog.sqlite3"))
        registry = AgentActivationRegistry(str(root / "empty-agent-activation.sqlite3"), catalog, {})
        task = self.create("handoff-unapproved")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "missing-specialist", "Do not run without approval.", "local_only",
            expires_at="2099-01-01T00:00:00+00:00",
        )
        self.runtime.record_handoff(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", handoff=handoff,
        )
        handoff_event = next(event for event in self.runtime.events(actor_id="alice", task_id=task.task_id)
                             if event.kind == "task.handoff")
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.accept_handoff(
                actor_id="alice", task_id=task.task_id, handoff_sequence=handoff_event.sequence,
                expected_version=self.store.get(task.task_id).version,
                expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
                activation_registry=registry,
            )

    def test_handoff_rejects_invalid_scope_expiry_and_unversioned_payload(self):
        invalid = (
            TaskHandoff("worker", "objective", "all_data", expires_at="2099-01-01T00:00:00+00:00"),
            TaskHandoff("worker", "objective", "local_only", expires_at="2099-01-01T00:00:00"),
            TaskHandoff("worker", "objective", "local_only", expires_at="2000-01-01T00:00:00+00:00"),
            TaskHandoff("worker", "objective", "local_only", expires_at="2099-01-01T00:00:00+00:00", schema_version=True),
            TaskHandoff("worker", "objective", "local_only", expires_at="2099-01-01T00:00:00+00:00" + "x" * 65),
            TaskHandoff("worker", "objective", "local_only", expires_at="2099-01-01T00:00:00+00:00" + "\n"),
        )
        for handoff in invalid:
            with self.subTest(handoff=handoff), self.assertRaises(ValueError):
                handoff.to_payload()

    def test_handoff_requires_current_lease_and_handoff_permission(self):
        task = self.create("handoff-auth")
        claimed = self.store.claim_next(worker_id="worker-a")
        handoff = TaskHandoff(
            "research-specialist", "Review safely.", "this_device_only",
            expires_at="2099-01-01T00:00:00+00:00",
        )
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_handoff(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version,
                expected_lease_generation="stale-generation",
                worker_id="worker-a", handoff=handoff,
            )
        denied = TaskRuntime(self.store, authorize=lambda actor, action, task_id: action != "task:handoff")
        with self.assertRaises(PermissionError):
            denied.record_handoff(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version,
                expected_lease_generation=claimed.lease_generation,
                worker_id="worker-a", handoff=handoff,
            )

    def test_event_stream_supports_bounded_incremental_pages(self):
        task = self.create("event-pagination")
        claimed = self.store.claim_next(worker_id="worker-a")
        first = self.runtime.record_progress(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", message="first update", percent=25,
        )
        self.runtime.record_progress(
            actor_id="alice", task_id=task.task_id,
            expected_version=first.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", message="second update", percent=50,
        )
        page_one = self.runtime.events(
            actor_id="alice", task_id=task.task_id, after_sequence=1, limit=1,
        )
        page_two = self.runtime.events(
            actor_id="alice", task_id=task.task_id,
            after_sequence=page_one[-1].sequence, limit=1,
        )
        self.assertEqual([event.sequence for event in page_one], [2])
        self.assertEqual([event.sequence for event in page_two], [3])
        self.assertEqual(page_one[0].payload["message"], "first update")
        with self.assertRaises(ValueError):
            self.runtime.events(actor_id="alice", task_id=task.task_id, limit=501)
        with self.assertRaises(PermissionError):
            self.runtime.events(actor_id="supervisor", task_id=task.task_id)

    def test_session_revocation_pages_beyond_first_hundred_queued_tasks(self):
        session = "revoked-session"
        protected = "different-session"
        definition = [{
            "name": "review", "action": "emit", "argument": "bounded",
            "requires_approval": True,
        }]
        approved_ids = []
        for index in range(105):
            task = self.runtime.enqueue(
                actor_id="alice", idempotency_key=f"session-page-{index}",
                name="approved-task", steps=definition,
            )
            approved = self.runtime.approve(
                actor_id="alice", task_id=task.task_id, session_id=session,
                expected_version=task.version,
            )
            approved_ids.append(approved.task_id)
        other = self.runtime.enqueue(
            actor_id="alice", idempotency_key="other-session-task",
            name="other-session-task", steps=definition,
        )
        self.runtime.approve(
            actor_id="alice", task_id=other.task_id, session_id=protected,
            expected_version=other.version,
        )
        unapproved = self.runtime.enqueue(
            actor_id="alice", idempotency_key="unapproved-task",
            name="unapproved-task", steps=definition,
        )

        cancelled = self.runtime.revoke_session_approvals(session)
        self.assertEqual({task.task_id for task in cancelled}, set(approved_ids))
        self.assertTrue(all(task.state == "cancelled" for task in cancelled))
        self.assertEqual(self.store.get(other.task_id).state, "queued")
        self.assertEqual(self.store.get(unapproved.task_id).state, "queued")

    def test_approval_and_audit_event_roll_back_together(self):
        definition = [{"name": "protected", "action": "emit", "argument": "work",
                       "requires_approval": True}]
        task = self.runtime.enqueue(actor_id="alice", idempotency_key="atomic-approval",
                                    name="protected-task", steps=definition)
        with self.store._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_approval_audit BEFORE INSERT ON task_events
                WHEN NEW.kind='task.approved'
                BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.approve(actor_id="alice", task_id=task.task_id,
                                 session_id="test-session", expected_version=task.version)
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "queued")
        self.assertEqual(unchanged.version, task.version)
        self.assertIsNone(unchanged.approved_by)
        self.assertEqual([event.kind for event in self.store.list_task_events(task.task_id)],
                         ["task.created"])

    def test_terminal_transition_and_audit_event_roll_back_together(self):
        task = self.create("atomic-completion")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_completion_audit BEFORE INSERT ON task_events
                WHEN NEW.kind='task.completed'
                BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.complete(actor_id="alice", task_id=task.task_id,
                                  expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
                                  result={"ok": True})
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertIsNone(unchanged.result)
        self.assertEqual([event.kind for event in self.store.list_task_events(task.task_id)],
                         ["task.created"])

    def test_terminal_source_task_cancels_reserved_handoff_and_clears_claim(self):
        task = self.create("terminal-cancels-handoff")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "INSERT INTO task_handoff_outbox "
                "(task_id, handoff_sequence, owner_hash, dispatch_key, target_worker, "
                "data_scope, handoff_payload_json, activation_version, activation_digest, "
                "activation_activated_at, activation_id, state, created_at, updated_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?)",
                (
                    task.task_id, 2, self.store.owner_digest("alice"), "d" * 64, "research-specialist",
                    "local_only", '{"schema_version":1,"target_worker":"research-specialist","expires_at":"2099-01-01T00:00:00+00:00"}',
                    "1.0.0", "a" * 64, "2026-12-18T00:00:00+00:00", "b" * 32,
                    "2026-12-18T00:00:00+00:00", "2026-12-18T00:00:00+00:00",
                    "2099-01-01T00:00:00+00:00",
                ),
            )
        claim = self.store.claim_reserved_handoff_dispatches(
            owner_hash=task.owner_hash, claimant_id="dispatcher-a"
        )[0]
        self.assertTrue(claim["claim_token"])
        completed = self.store.transition_with_event(
            task.task_id, expected_version=claimed.version, to_state="succeeded",
            event_kind="task.completed", actor_id="worker-a",
            event_payload={"state_version": claimed.version + 1},
            result={"ok": True}, expected_lease_owner="worker-a",
            expected_lease_generation=claimed.lease_generation,
        )
        self.assertEqual(completed.state, "succeeded")
        with self.store._connect() as db:
            row = db.execute(
                "SELECT state, claim_token, claimed_by, claim_expires_at "
                "FROM task_handoff_outbox WHERE task_id=?",
                (task.task_id,),
            ).fetchone()
        self.assertEqual(row["state"], "cancelled")
        self.assertIsNone(row["claim_token"])
        self.assertIsNone(row["claimed_by"])
        self.assertIsNone(row["claim_expires_at"])
        self.assertEqual(
            self.store.claim_reserved_handoff_dispatches(
                owner_hash=task.owner_hash, claimant_id="dispatcher-b"
            ),
            [],
        )

    def test_execution_evidence_is_owner_scoped_and_recoverable_only_after_success(self):
        self.grants.update({
            "agent:evidence:stage",
            "agent:evidence:recover",
            "agent:evidence:recover:list",
        })
        task = self.create("staged-output")
        claimed = self.claim(task)
        payload = b"bounded worker output"
        staged = self.runtime.stage_execution_evidence(
            actor_id="alice", task_id=task.task_id, content=payload,
        )
        self.assertEqual(staged.content, payload)
        self.assertEqual(staged.size_bytes, len(payload))
        with self.assertRaises(StagedEvidenceDenied):
            self.runtime.get_execution_evidence(
                actor_id="alice", task_id=task.task_id,
            )
        with self.assertRaises(StagedEvidenceDenied):
            self.runtime.get_execution_evidence(
                actor_id="bob", task_id=task.task_id,
            )

        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
            result={"ok": True},
        )
        self.assertEqual(completed.state, "succeeded")
        recovered = self.runtime.get_execution_evidence(
            actor_id="alice", task_id=task.task_id,
        )
        self.assertEqual(recovered.content, payload)
        self.assertEqual(
            self.runtime.list_recoverable_execution_evidence(actor_id="alice"),
            (task.task_id,),
        )

    def test_authorization_fails_closed(self):
        with self.assertRaises(PermissionError):
            TaskRuntime(self.store).enqueue(actor_id="alice", idempotency_key="no-auth",
                                            name="task", steps=self.steps)
        broken = TaskRuntime(self.store, authorize=lambda *_: (_ for _ in ()).throw(RuntimeError()))
        with self.assertRaises(PermissionError):
            broken.enqueue(actor_id="alice", idempotency_key="broken-auth",
                           name="task", steps=self.steps)

    def test_stale_lease_generation_cannot_record_progress_or_complete(self):
        progress_task = self.create("stale-generation-progress")
        progress_claim = self.claim(progress_task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_generation=? WHERE run_id=?",
                ("rotated-generation", progress_task.task_id),
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_progress(
                actor_id="alice", task_id=progress_task.task_id,
                expected_version=progress_claim.version, expected_lease_generation=progress_claim.lease_generation, worker_id="worker-a",
                message="stale generation",
            )
        self.assertEqual(self.store.get(progress_task.task_id).version, progress_claim.version)
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_artifact(
                actor_id="alice", task_id=progress_task.task_id,
                expected_version=progress_claim.version,
                expected_lease_generation=progress_claim.lease_generation,
                worker_id="worker-a", artifact_type="report", reference="artifact://stale",
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.fail(
                actor_id="alice", task_id=progress_task.task_id,
                expected_version=progress_claim.version,
                expected_lease_generation=progress_claim.lease_generation,
                worker_id="worker-a", error_code="stale_worker",
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.renew_lease(
                actor_id="alice", task_id=progress_task.task_id,
                expected_version=progress_claim.version,
                expected_lease_generation=progress_claim.lease_generation,
                worker_id="worker-a",
            )

        complete_task = self.create("stale-generation-completion")
        complete_claim = self.claim(complete_task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_generation=? WHERE run_id=?",
                ("rotated-generation", complete_task.task_id),
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.complete(
                actor_id="alice", task_id=complete_task.task_id,
                expected_version=complete_claim.version, expected_lease_generation=complete_claim.lease_generation, worker_id="worker-a",
                result={"ok": True},
            )
        unchanged = self.store.get(complete_task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, complete_claim.version)

    def test_progress_is_versioned_and_durable(self):
        task = self.create()
        claimed = self.claim(task)
        updated = self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", message="Analyzing", percent=25)
        self.assertEqual(updated.version, claimed.version + 1)
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", message="stale")
        self.assertEqual([e.kind for e in self.runtime.events(actor_id="alice", task_id=task.task_id)],
                         ["task.created", "task.progress"])

    def test_artifact_is_journaled(self):
        task = self.create()
        claimed = self.claim(task)
        self.runtime.record_artifact(actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", artifact_type="report",
            reference="artifact://report-1", metadata={"format": "markdown"})
        event = self.runtime.events(actor_id="alice", task_id=task.task_id)[-1]
        self.assertEqual(event.kind, "task.artifact")
        self.assertEqual(event.payload["reference"], "artifact://report-1")

    def test_only_current_worker_can_complete(self):
        task = self.create()
        claimed = self.claim(task)
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.complete(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-b", result={})
        done = self.runtime.complete(actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", result={"ok": True})
        self.assertEqual(done.state, "succeeded")
        self.assertEqual(self.runtime.events(actor_id="alice", task_id=task.task_id)[-1].kind,
                         "task.completed")

    def test_expired_lease_cannot_complete(self):
        task = self.create()
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute("UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                       (task.task_id,))
        with self.assertRaises(WorkflowConflict):
            self.runtime.complete(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", result={})


    def test_expired_lease_cannot_append_progress_or_artifact(self):
        task = self.create("expired-progress-artifact")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_progress(
                actor_id="alice", task_id=task.task_id, expected_version=claimed.version, expected_lease_generation=claimed.lease_generation,
                worker_id="worker-a", message="stale worker",
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_artifact(
                actor_id="alice", task_id=task.task_id, expected_version=claimed.version, expected_lease_generation=claimed.lease_generation,
                worker_id="worker-a", artifact_type="report", reference="artifact://stale",
            )
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.version, claimed.version)
        events = self.store.list_task_events(task.task_id)
        self.assertEqual([event.kind for event in events], ["task.created"])

    def test_wrong_worker_cannot_append_progress_or_artifact(self):
        task = self.create("wrong-worker-progress-artifact")
        claimed = self.claim(task)
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_progress(
                actor_id="alice", task_id=task.task_id, expected_version=claimed.version, expected_lease_generation=claimed.lease_generation,
                worker_id="worker-b", message="not my lease",
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_artifact(
                actor_id="alice", task_id=task.task_id, expected_version=claimed.version, expected_lease_generation=claimed.lease_generation,
                worker_id="worker-b", artifact_type="report", reference="artifact://wrong",
            )
        self.assertEqual(self.store.get(task.task_id).version, claimed.version)

    def test_expired_lease_cannot_fail(self):
        task = self.create("expired-failure")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.fail(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
                error_code="provider_error",
            )
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertIsNone(unchanged.error_code)

    def test_store_terminal_transition_rechecks_live_lease_atomically(self):
        task = self.create("atomic-expired-lease")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                task.task_id, expected_version=claimed.version, to_state="failed",
                error_code="provider_error", event_kind="task.failed", actor_id="alice",
                event_payload={"error_code": "provider_error", "state_version": claimed.version + 1},
                expected_lease_owner="worker-a",
            )
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-a")

    def test_cancel_is_versioned_and_terminal(self):
        task = self.create()
        cancelled = self.runtime.cancel(actor_id="alice", task_id=task.task_id,
                                         expected_version=task.version)
        self.assertEqual(cancelled.state, "cancelled")
        self.assertEqual(self.runtime.events(actor_id="alice", task_id=task.task_id)[-1].kind,
                         "task.cancelled")
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.cancel(actor_id="alice", task_id=task.task_id,
                                 expected_version=cancelled.version)


    def test_retry_requires_permission_and_failed_or_interrupted_state(self):
        task = self.create("retry-permission")
        with self.assertRaises(PermissionError):
            self.runtime.retry_failed(actor_id="supervisor", task_id=task.task_id,
                                      expected_version=task.version)
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                      expected_version=task.version)

    def test_retry_creates_fresh_task_with_provenance_and_is_idempotent(self):
        task = self.create("retry-source")
        claimed = self.claim(task)
        failed = self.runtime.fail(actor_id="alice", task_id=task.task_id,
                                   expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
                                   error_code="provider_error")
        retried = self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                             expected_version=failed.version)
        self.assertNotEqual(retried.task_id, task.task_id)
        self.assertEqual(retried.state, "queued")
        self.assertEqual(retried.attempts, 0)
        events = self.runtime.events(actor_id="alice", task_id=retried.task_id)
        self.assertEqual([event.kind for event in events], ["task.created"])
        self.assertEqual(events[0].payload["retry_of"], task.task_id)
        again = self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                          expected_version=failed.version)
        self.assertEqual(again.task_id, retried.task_id)

    def test_retry_rejects_stale_version_and_requires_fresh_approval(self):
        protected_steps = [{"name": "protected", "action": "emit", "argument": "work",
                            "requires_approval": True}]
        task = self.runtime.enqueue(actor_id="alice", idempotency_key="retry-protected",
                                    name="protected-task", steps=protected_steps)
        approved = self.store.approve(task.task_id, actor_id="alice", session_id="test-session",
                                      expected_version=task.version)
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertIsNotNone(claimed)
        failed = self.runtime.fail(actor_id="alice", task_id=task.task_id,
                                   expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
                                   error_code="provider_error")
        retried = self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                            expected_version=failed.version)
        with self.assertRaises(WorkflowConflict):
            self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                      expected_version=task.version)
        self.assertIsNone(self.store.claim_next(worker_id="worker-b"))
        self.assertEqual(self.store.get(retried.task_id).state, "queued")

    def test_invalid_progress_payload_is_rejected(self):
        task = self.create()
        claimed = self.claim(task)
        with self.assertRaises(ValueError):
            self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", message="x" * 1001)
        with self.assertRaises(ValueError):
            self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a", message="ok", percent=True)

    def test_expired_lease_recovery_is_authorized_and_journaled(self):
        task = self.create("recover-expired")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute("UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                       (task.task_id,))
        with self.assertRaises(PermissionError):
            self.runtime.recover_expired(actor_id="alice")
        recovered = self.runtime.recover_expired(actor_id="supervisor")
        self.assertEqual([item.task_id for item in recovered], [task.task_id])
        self.assertEqual(recovered[0].state, "interrupted")
        events = self.runtime.events(actor_id="alice", task_id=task.task_id)
        self.assertEqual(events[-1].kind, "task.interrupted")
        self.assertFalse(events[-1].payload["automatic_replay"])

    def test_expired_lease_and_interruption_event_roll_back_together(self):
        task = self.create("recover-expired-atomic")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )
            db.execute("""
                CREATE TRIGGER reject_interrupted_audit BEFORE INSERT ON task_events
                WHEN NEW.kind='task.interrupted'
                BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.recover_expired(actor_id="supervisor")
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-a")
        self.assertEqual([event.kind for event in self.store.list_task_events(task.task_id)],
                         ["task.created"])


if __name__ == "__main__":
    unittest.main()
