import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from automation.workflow_store import (
    WorkflowConflict, WorkflowRunStore, WorkflowTransitionError,
)


class WorkflowRunStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "workflows.sqlite3"))
        self.definition = [
            {"name": "review", "action": "emit", "argument": "check this", "requires_approval": True}
        ]

    def create(self, key="workflow-1"):
        return self.store.create(
            idempotency_key=key, workflow_name="release-check", definition=self.definition
        )

    def test_create_and_idempotent_retry(self):
        first = self.create()
        second = self.create()
        self.assertEqual(first.run_id, second.run_id)
        self.assertEqual(first.state, "queued")
        self.assertEqual(first.version, 0)
        self.assertEqual(first.definition, self.definition)

    def test_idempotent_create_does_not_fabricate_missing_creation_evidence(self):
        run = self.store.create(
            idempotency_key="missing-creation-proof", workflow_name="proof-check",
            definition=self.definition, owner_hash=self.store.owner_digest("alice"),
            event_actor_id="alice", event_payload={"name": "proof-check", "step_count": 1},
        )
        with self.store._connect() as db:
            db.execute("DELETE FROM task_events WHERE task_id=?", (run.run_id,))
        with self.assertRaises(WorkflowTransitionError):
            self.store.create(
                idempotency_key="missing-creation-proof", workflow_name="proof-check",
                definition=self.definition, owner_hash=self.store.owner_digest("alice"),
                event_actor_id="alice", event_payload={"name": "proof-check", "step_count": 1},
            )

    def test_creation_event_and_run_roll_back_atomically(self):
        with self.store._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_creation_audit BEFORE INSERT ON task_events
                WHEN NEW.kind='task.created'
                BEGIN SELECT RAISE(ABORT, 'injected creation audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create(
                idempotency_key="atomic-create", workflow_name="atomic-task",
                definition=self.definition, owner_hash=self.store.owner_digest("alice"),
                event_actor_id="alice", event_payload={"name": "atomic-task", "step_count": 1},
            )
        self.assertEqual(self.store.list_runs(), [])

    def test_concurrent_idempotent_creates_return_same_run(self):
        results = []
        errors = []
        barrier = threading.Barrier(6)

        def create():
            try:
                barrier.wait(timeout=3)
                results.append(self.create(key="concurrent-key").run_id)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=create) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 6)
        self.assertEqual(len(set(results)), 1)

    def test_claim_next_is_atomic_across_workers(self):
        queued = self.create(key="single-claim")
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        barrier = threading.Barrier(8)
        claims = []
        errors = []

        def claim(worker):
            try:
                barrier.wait(timeout=3)
                claims.append(self.store.claim_next(worker_id=worker))
            except Exception as exc:
                errors.append(exc)

        workers = [threading.Thread(target=claim, args=(f"worker-{i}",)) for i in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)
        self.assertEqual(errors, [])
        winners = [claim for claim in claims if claim is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0].run_id, queued.run_id)
        self.assertEqual(winners[0].state, "running")
        self.assertEqual(winners[0].attempts, 1)

    def test_lease_renewal_is_owner_and_version_bound(self):
        queued = self.create(key="renew")
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        claimed = self.store.claim_next(worker_id="worker-a", lease_seconds=30)
        self.assertEqual(claimed.run_id, queued.run_id)
        renewed = self.store.renew_lease(
            claimed.run_id, worker_id="worker-a", expected_version=claimed.version,
            lease_seconds=60,
        )
        self.assertEqual(renewed.version, claimed.version + 1)
        self.assertGreater(
            datetime.fromisoformat(renewed.lease_expires_at),
            datetime.fromisoformat(claimed.lease_expires_at),
        )
        with self.assertRaises(WorkflowTransitionError):
            self.store.renew_lease(
                renewed.run_id, worker_id="worker-b", expected_version=renewed.version
            )
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                renewed.run_id, worker_id="worker-a", expected_version=claimed.version
            )

    def test_expired_lease_cannot_be_renewed(self):
        queued = self.create(key="expired-renew")
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        claimed = self.store.claim_next(worker_id="worker-a", lease_seconds=1)
        self.assertEqual(claimed.run_id, queued.run_id)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(), claimed.run_id),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                claimed.run_id, worker_id="worker-a", expected_version=claimed.version
            )

    def test_expired_lease_with_non_utc_offset_cannot_be_renewed(self):
        queued = self.create(key="expired-renew-offset")
        queued = self.store.approve(
            queued.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=queued.version,
        )
        claimed = self.store.claim_next(worker_id="worker-a", lease_seconds=30)
        expired_instant = datetime.now(timezone.utc) - timedelta(seconds=2)
        non_utc_expiry = expired_instant.astimezone(
            timezone(timedelta(hours=2))
        ).isoformat()
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (non_utc_expiry, claimed.run_id),
            )
        with self.assertRaisesRegex(WorkflowConflict, "expired or invalid"):
            self.store.renew_lease(
                claimed.run_id, worker_id="worker-a",
                expected_version=claimed.version,
            )

    def test_protected_workflow_cannot_be_claimed_without_approval(self):
        run = self.create(key="approval-required")
        self.assertIsNone(self.store.claim_next(worker_id="worker-a"))
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition(run.run_id, expected_version=run.version, to_state="running", lease_owner="worker-a")
        self.assertEqual(self.store.get(run.run_id).state, "queued")

    def test_approval_is_versioned_and_allows_claim(self):
        run = self.create(key="approval-versioned")
        approved = self.store.approve(run.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=run.version)
        self.assertEqual(approved.version, run.version + 1)
        self.assertEqual(approved.approved_by, "reviewer-1")
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertEqual(claimed.run_id, run.run_id)
        self.assertEqual(claimed.state, "running")

    def test_stale_approval_version_is_rejected(self):
        run = self.create(key="approval-stale")
        with self.assertRaises(WorkflowConflict):
            self.store.approve(run.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=run.version + 1)

    def test_approval_requires_a_nonempty_actor(self):
        run = self.create(key="approval-actor")
        with self.assertRaises(ValueError):
            self.store.approve(run.run_id, actor_id=" ", session_id="session-1", expected_version=run.version)
    def test_idempotency_payload_mismatch_is_rejected(self):
        self.create()
        with self.assertRaises(WorkflowConflict):
            self.store.create(
                idempotency_key="workflow-1",
                workflow_name="other",
                definition=self.definition,
            )

    def test_state_transitions_are_versioned(self):
        queued = self.create()
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        running = self.store.transition(
            queued.run_id, expected_version=queued.version, to_state="running", lease_owner="worker-a"
        )
        self.assertEqual(running.state, "running")
        self.assertEqual(running.version, 2)
        self.assertEqual(running.attempts, 1)
        succeeded = self.store.transition(
            running.run_id, expected_version=running.version, to_state="succeeded",
            result={"steps_completed": 1},
        )
        self.assertEqual(succeeded.state, "succeeded")
        self.assertEqual(succeeded.result, {"steps_completed": 1})
        self.assertIsNone(succeeded.lease_owner)

    def test_stale_version_and_illegal_transition_fail(self):
        run = self.create()
        with self.assertRaises(WorkflowConflict):
            self.store.transition(run.run_id, expected_version=4, to_state="running", lease_owner="w")
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition(run.run_id, expected_version=0, to_state="succeeded")

    def test_running_requires_owner_and_bounded_lease(self):
        run = self.create()
        with self.assertRaises(ValueError):
            self.store.transition(run.run_id, expected_version=0, to_state="running")
        with self.assertRaises(ValueError):
            self.store.transition(
                run.run_id, expected_version=0, to_state="running", lease_owner="worker", lease_seconds=0
            )

    def test_expired_lease_is_interrupted_not_replayed(self):
        run = self.create()
        run = self.store.approve(run.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=run.version)
        running = self.store.transition(
            run.run_id, expected_version=run.version, to_state="running",
            lease_owner="worker-a", lease_seconds=1,
        )
        expired = self.store.mark_expired_running_as_interrupted(
            now=datetime.now(timezone.utc) + timedelta(seconds=5)
        )
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0].run_id, running.run_id)
        self.assertEqual(expired[0].state, "interrupted")
        self.assertEqual(expired[0].error_code, "lease_expired")
        self.assertIsNone(expired[0].lease_owner)
        self.assertEqual(self.store.get(run.run_id).state, "interrupted")

    def test_recovery_quarantines_running_tasks_with_missing_or_malformed_leases(self):
        missing = self.create(key="missing-worker-lease")
        malformed = self.create(key="malformed-worker-lease")
        naive = self.create(key="naive-worker-lease")
        missing = self.store.approve(
            missing.run_id, actor_id="operator", session_id="test-session",
            expected_version=missing.version,
        )
        missing = self.store.transition(
            missing.run_id, expected_version=missing.version, to_state="running",
            lease_owner="worker-missing",
        )
        malformed = self.store.approve(
            malformed.run_id, actor_id="operator", session_id="test-session",
            expected_version=malformed.version,
        )
        malformed = self.store.transition(
            malformed.run_id, expected_version=malformed.version, to_state="running",
            lease_owner="worker-malformed",
        )
        naive = self.store.approve(
            naive.run_id, actor_id="operator", session_id="test-session",
            expected_version=naive.version,
        )
        naive = self.store.transition(
            naive.run_id, expected_version=naive.version, to_state="running",
            lease_owner="worker-naive",
        )
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=NULL WHERE run_id=?",
                (missing.run_id,),
            )
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='not-a-timestamp' WHERE run_id=?",
                (malformed.run_id,),
            )
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (datetime.now(timezone.utc).replace(tzinfo=None).isoformat(), naive.run_id),
            )

        recovered = self.store.recover_expired_with_events(
            actor_id="recovery-service", limit=10,
        )
        by_id = {item.run_id: item for item in recovered}
        self.assertEqual(by_id[missing.run_id].state, "interrupted")
        self.assertEqual(by_id[missing.run_id].error_code, "lease_invalid")
        self.assertEqual(by_id[malformed.run_id].state, "interrupted")
        self.assertEqual(by_id[malformed.run_id].error_code, "lease_invalid")
        self.assertEqual(by_id[naive.run_id].state, "interrupted")
        self.assertEqual(by_id[naive.run_id].error_code, "lease_invalid")
        for task_id in (missing.run_id, malformed.run_id, naive.run_id):
            events = self.store.list_task_events(task_id)
            self.assertEqual(events[-1].kind, "task.interrupted")
            self.assertFalse(events[-1].payload["automatic_replay"])

    def test_legacy_recovery_quarantines_timezone_naive_lease(self):
        run = self.create(key="legacy-naive-lease")
        run = self.store.approve(
            run.run_id, actor_id="operator", session_id="test-session",
            expected_version=run.version,
        )
        run = self.store.transition(
            run.run_id, expected_version=run.version, to_state="running",
            lease_owner="worker-legacy",
        )
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (datetime.now(timezone.utc).replace(tzinfo=None).isoformat(), run.run_id),
            )
        recovered = self.store.mark_expired_running_as_interrupted()
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0].error_code, "lease_invalid")
        self.assertEqual(recovered[0].state, "interrupted")

    def test_lease_expiry_requires_timezone_aware_clock(self):
        with self.assertRaises(ValueError):
            self.store.mark_expired_running_as_interrupted(now=datetime.now())

    def test_definition_validation_happens_before_persistence(self):
        with self.assertRaises(ValueError):
            self.store.create(
                idempotency_key="invalid", workflow_name="bad",
                definition=[{"name": "x", "action": "emit"}, {"name": "x", "action": "emit"}],
            )
        self.assertEqual(self.store.list_runs(), [])

    def test_payload_and_result_limits(self):
        with self.assertRaises(ValueError):
            self.store.create(
                idempotency_key="oversized", workflow_name="x",
                definition=[{"name": "x", "action": "emit", "argument": "a" * 2100}],
            )
        run = self.create()
        run = self.store.approve(run.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=run.version)
        running = self.store.transition(
            run.run_id, expected_version=run.version, to_state="running", lease_owner="w"
        )
        with self.assertRaises(ValueError):
            self.store.transition(
                run.run_id, expected_version=running.version, to_state="succeeded",
                result={"huge": "x" * 20_000},
            )

    def test_owner_scoped_reads_hide_other_owners_and_legacy_runs(self):
        alice = self.store.create(
            idempotency_key="alice-owned", workflow_name="private",
            definition=self.definition, owner_hash=self.store.owner_digest("alice"),
        )
        bob = self.store.create(
            idempotency_key="bob-owned", workflow_name="private",
            definition=self.definition, owner_hash=self.store.owner_digest("bob"),
        )
        legacy = self.create(key="legacy-unowned")
        self.assertEqual(self.store.get_for_owner(alice.run_id, owner_id="alice").run_id, alice.run_id)
        self.assertIsNone(self.store.get_for_owner(bob.run_id, owner_id="alice"))
        self.assertIsNone(self.store.get_for_owner(legacy.run_id, owner_id="alice"))
        self.assertEqual([run.run_id for run in self.store.list_for_owner(owner_id="alice")], [alice.run_id])
        self.assertEqual([run.run_id for run in self.store.list_for_owner(owner_id="bob")], [bob.run_id])

    def test_owner_scoped_idempotency_rejects_cross_owner_reuse(self):
        self.store.create(
            idempotency_key="shared-owned-key", workflow_name="private",
            definition=self.definition, owner_hash=self.store.owner_digest("alice"),
        )
        with self.assertRaises(WorkflowConflict):
            self.store.create(
                idempotency_key="shared-owned-key", workflow_name="private",
                definition=self.definition, owner_hash=self.store.owner_digest("bob"),
            )

    def test_owner_digest_rejects_nul_bytes(self):
        with self.assertRaisesRegex(ValueError, "owner_id must be non-empty bounded text"):
            self.store.owner_digest("alice\x00admin")

    def test_owner_hash_validation(self):
        with self.assertRaises(ValueError):
            self.store.create(
                idempotency_key="bad-owner-hash", workflow_name="private",
                definition=self.definition, owner_hash="alice",
            )
        with self.assertRaises(ValueError):
            self.store.list_for_owner(owner_id=" ")

    def test_list_state_and_limits(self):
        self.create()
        self.assertEqual(len(self.store.list_runs(state="queued")), 1)
        with self.assertRaises(ValueError):
            self.store.list_runs(limit=101)

    def test_connections_are_closed(self):
        run = self.create()
        self.store.get(run.run_id)
        import os
        os.remove(Path(self.tmp.name) / "workflows.sqlite3")
        self.assertFalse((Path(self.tmp.name) / "workflows.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()
