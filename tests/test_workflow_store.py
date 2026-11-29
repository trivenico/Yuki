from contextlib import contextmanager
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from automation.workflow_store import (
    WorkflowConflict, WorkflowRunStore, WorkflowTransitionError,
)


class _RecordingFence:
    def __init__(self):
        self.acquisitions = 0
        self.active = 0

    @contextmanager
    def lease(self):
        self.acquisitions += 1
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1


class WorkflowRunStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "workflows.sqlite3"))
        self.definition = [
            {"name": "review", "action": "emit", "argument": "check this", "requires_approval": True}
        ]

    def test_maintenance_fence_wraps_schema_setup_and_workflow_database_use(self):
        fence = _RecordingFence()
        store = WorkflowRunStore(
            str(Path(self.tmp.name) / "fenced-workflows.sqlite3"),
            maintenance_fence=fence,
        )
        self.assertGreaterEqual(fence.acquisitions, 1)
        before = fence.acquisitions
        store.create(
            idempotency_key="fenced-create",
            workflow_name="fenced-workflow",
            definition=self.definition,
        )
        self.assertGreater(fence.acquisitions, before)
        self.assertEqual(fence.active, 0)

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

    def test_expired_approval_cannot_be_claimed(self):
        run = self.create(key="approval-expired-claim")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-expired",
            expected_version=run.version,
        )
        self.assertIsNotNone(approved.approved_expires_at)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET approved_expires_at=? WHERE run_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), run.run_id),
            )
        self.assertIsNone(self.store.claim_next(worker_id="worker-expired"))
        self.assertEqual(self.store.get(run.run_id).state, "queued")

    def test_expired_approval_cannot_use_direct_running_transition(self):
        run = self.create(key="approval-expired-transition")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-expired",
            expected_version=run.version,
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET approved_expires_at=? WHERE run_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), run.run_id),
            )
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition(
                approved.run_id, expected_version=approved.version,
                to_state="running", lease_owner="worker-expired",
            )
        self.assertEqual(self.store.get(run.run_id).state, "queued")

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


    def test_revoked_approval_session_cannot_be_claimed_after_store_restart(self):
        run = self.create(key="revoked-session-restart")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-revoked",
            expected_version=run.version,
        )
        self.assertTrue(self.store.revoke_approval_session("session-revoked"))
        restarted = WorkflowRunStore(self.store.database_path)
        self.assertIsNone(restarted.claim_next(worker_id="worker-after-restart"))
        with self.assertRaises(WorkflowTransitionError):
            restarted.transition(
                approved.run_id, expected_version=approved.version,
                to_state="running", lease_owner="worker-after-restart",
            )
        with self.assertRaises(WorkflowTransitionError):
            restarted.approve(
                approved.run_id, actor_id="reviewer-1", session_id="session-revoked",
                expected_version=approved.version,
            )

    def test_evented_approval_rejects_revoked_session(self):
        run = self.create(key="evented-approval-after-revoke")
        self.store.revoke_approval_session("session-revoked")
        with self.assertRaises(WorkflowTransitionError):
            self.store.approve_with_event(
                run.run_id, actor_id="reviewer-1", session_id="session-revoked",
                expected_version=run.version,
            )

    def test_claim_and_revocation_have_explicit_serialized_ordering(self):
        revoked_first = self.create(key="revoke-before-claim")
        revoked_first = self.store.approve(
            revoked_first.run_id, actor_id="reviewer-1", session_id="session-a",
            expected_version=revoked_first.version,
        )
        self.store.revoke_approval_session("session-a")
        self.assertIsNone(self.store.claim_next(worker_id="worker-a"))

        claim_first = self.create(key="claim-before-revoke")
        claim_first = self.store.approve(
            claim_first.run_id, actor_id="reviewer-1", session_id="session-b",
            expected_version=claim_first.version,
        )
        claimed = self.store.claim_next(worker_id="worker-b")
        self.assertEqual(claimed.run_id, claim_first.run_id)
        self.store.revoke_approval_session("session-b")
        self.assertEqual(self.store.get(claim_first.run_id).state, "running")



    def test_lease_generation_increments_on_each_claim_and_survives_renewal(self):
        queued = self.store.create(
            idempotency_key="lease-generation",
            workflow_name="lease-generation",
            definition=[{"name": "step", "action": "emit", "argument": "x",
                         "requires_approval": False}],
        )
        first = self.store.claim_next(worker_id="worker-a")
        self.assertEqual(first.lease_generation, 1)
        renewed = self.store.renew_lease(
            first.run_id, worker_id="worker-a", expected_version=first.version,
        )
        self.assertEqual(renewed.lease_generation, first.lease_generation)
        self.assertEqual(renewed.lease_owner, first.lease_owner)

    def test_lease_generation_is_monotonic_when_same_worker_reclaims(self):
        queued = self.store.create(
            idempotency_key="lease-generation-reclaim",
            workflow_name="lease-generation",
            definition=[{"name": "step", "action": "emit", "argument": "x",
                         "requires_approval": False}],
        )
        first = self.store.claim_next(worker_id="same-worker")
        self.assertEqual(first.lease_generation, 1)
        failed = self.store.transition(
            first.run_id, expected_version=first.version,
            to_state="failed", error_code="test_failure",
        )
        requeued = self.store.transition(
            failed.run_id, expected_version=failed.version,
            to_state="queued",
        )
        second = self.store.transition(
            requeued.run_id, expected_version=requeued.version,
            to_state="running", lease_owner="same-worker",
        )
        self.assertEqual(second.lease_generation, 2)




    def test_generic_transition_cannot_bypass_credential_fenced_terminal_states(self):
        run = self.store.create(
            idempotency_key="credential-transition-bypass",
            workflow_name="credential-transition-bypass",
            definition=[{"name": "step", "action": "emit", "argument": "x",
                         "requires_approval": False}],
        )
        claim = self.store.claim_next_with_credential(worker_id="worker-a")
        for state in ("succeeded", "failed", "cancelled", "interrupted"):
            with self.subTest(state=state), self.assertRaises(WorkflowTransitionError):
                self.store.transition(
                    run.run_id, expected_version=claim.run.version,
                    to_state=state, result={"ok": True},
                )
            self.assertEqual(self.store.get(run.run_id).state, "running")


    def test_credential_claim_persists_only_hash_and_renews_same_lease(self):
        run = self.store.create(
            idempotency_key="credential-claim",
            workflow_name="credential-claim",
            definition=[{"name": "step", "action": "emit", "argument": "x",
                         "requires_approval": False}],
        )
        claim = self.store.claim_next_with_credential(worker_id="worker-secure")
        self.assertEqual(claim.run.run_id, run.run_id)
        self.assertGreaterEqual(len(claim.lease_token), 40)
        self.assertTrue(self.store.verify_lease_credential(
            run.run_id, worker_id="worker-secure",
            lease_generation=claim.run.lease_generation, lease_token=claim.lease_token,
        ))
        import hashlib
        with self.store._connect() as db:
            row = db.execute(
                "SELECT lease_token_hash FROM workflow_runs WHERE run_id=?", (run.run_id,)
            ).fetchone()
        self.assertEqual(
            row["lease_token_hash"],
            hashlib.sha256(claim.lease_token.encode("ascii")).hexdigest(),
        )
        self.assertNotEqual(row["lease_token_hash"], claim.lease_token)
        renewed = self.store.renew_lease_with_credential(
            run.run_id, worker_id="worker-secure",
            lease_generation=claim.run.lease_generation,
            lease_token=claim.lease_token, expected_version=claim.run.version,
        )
        self.assertEqual(renewed.lease_generation, claim.run.lease_generation)
        self.assertTrue(self.store.verify_lease_credential(
            run.run_id, worker_id="worker-secure",
            lease_generation=renewed.lease_generation, lease_token=claim.lease_token,
        ))


    def test_standalone_terminal_event_cannot_bypass_atomic_transition(self):
        run = self.store.create(
            idempotency_key="terminal-event-bypass",
            workflow_name="terminal-event-bypass",
            definition=[{"name": "step", "action": "emit", "argument": "x",
                         "requires_approval": False}],
        )
        claim = self.store.claim_next_with_credential(worker_id="worker-terminal")
        with self.assertRaises(WorkflowTransitionError):
            self.store.append_task_event(
                run.run_id, kind="task.completed", actor_id="worker-terminal",
                payload={"state_version": claim.run.version + 1},
                expected_version=claim.run.version,
                worker_id="worker-terminal",
                lease_generation=claim.run.lease_generation,
                lease_token=claim.lease_token,
            )
        self.assertEqual(self.store.get(run.run_id).state, "running")
        self.assertEqual(self.store.get(run.run_id).version, claim.run.version)


    def test_stale_credential_rejected_after_same_worker_reclaims(self):
        run = self.store.create(
            idempotency_key="credential-reclaim",
            workflow_name="credential-reclaim",
            definition=[{"name": "step", "action": "emit", "argument": "x",
                         "requires_approval": False}],
        )
        first = self.store.claim_next_with_credential(worker_id="same-worker")
        failed = self.store.transition_with_event(
            run.run_id, expected_version=first.run.version,
            to_state="failed", error_code="test_failure",
            event_kind="task.failed", actor_id="test-worker",
            event_payload={"error_code": "test_failure"},
            worker_id="same-worker", lease_generation=first.run.lease_generation,
            lease_token=first.lease_token,
        )
        queued = self.store.transition(
            failed.run_id, expected_version=failed.version, to_state="queued",
        )
        second = self.store.claim_next_with_credential(worker_id="same-worker")
        self.assertEqual(second.run.lease_generation, first.run.lease_generation + 1)
        self.assertNotEqual(second.lease_token, first.lease_token)
        self.assertFalse(self.store.verify_lease_credential(
            run.run_id, worker_id="same-worker",
            lease_generation=first.run.lease_generation, lease_token=first.lease_token,
        ))
        with self.assertRaises(WorkflowTransitionError):
            self.store.renew_lease_with_credential(
                run.run_id, worker_id="same-worker",
                lease_generation=first.run.lease_generation,
                lease_token=first.lease_token, expected_version=second.run.version,
            )

    def test_pre_dispatch_authorization_is_fenced_to_exact_claim_credential(self):
        run = self.store.create(
            idempotency_key="dispatch-credential-fence",
            workflow_name="dispatch-credential-fence",
            definition=[{"name": "step", "action": "emit", "argument": "x",
                         "requires_approval": False}],
        )
        first = self.store.claim_next_with_credential(worker_id="same-dispatch-worker")
        self.assertTrue(self.store.is_execution_authorized(
            run.run_id, worker_id="same-dispatch-worker",
            lease_generation=first.run.lease_generation,
            lease_token=first.lease_token,
        ))
        failed = self.store.transition_with_event(
            run.run_id, expected_version=first.run.version,
            to_state="failed", error_code="test_failure",
            event_kind="task.failed", actor_id="same-dispatch-worker",
            event_payload={"error_code": "test_failure"},
            worker_id="same-dispatch-worker",
            lease_generation=first.run.lease_generation,
            lease_token=first.lease_token,
        )
        self.store.transition(
            failed.run_id, expected_version=failed.version, to_state="queued",
        )
        second = self.store.claim_next_with_credential(worker_id="same-dispatch-worker")
        self.assertFalse(self.store.is_execution_authorized(
            run.run_id, worker_id="same-dispatch-worker",
            lease_generation=first.run.lease_generation,
            lease_token=first.lease_token,
        ))
        self.assertFalse(self.store.is_execution_authorized(
            run.run_id, worker_id="same-dispatch-worker",
            lease_generation=second.run.lease_generation,
            lease_token=first.lease_token,
        ))
        self.assertTrue(self.store.is_execution_authorized(
            run.run_id, worker_id="same-dispatch-worker",
            lease_generation=second.run.lease_generation,
            lease_token=second.lease_token,
        ))

    def test_expired_credential_cannot_be_verified_or_renewed(self):
        run = self.store.create(
            idempotency_key="credential-expired",
            workflow_name="credential-expired",
            definition=[{"name": "step", "action": "emit", "argument": "x",
                         "requires_approval": False}],
        )
        claim = self.store.claim_next_with_credential(
            worker_id="worker-expired", lease_seconds=1,
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(), run.run_id),
            )
        self.assertFalse(self.store.verify_lease_credential(
            run.run_id, worker_id="worker-expired",
            lease_generation=claim.run.lease_generation, lease_token=claim.lease_token,
        ))
        with self.assertRaises(WorkflowTransitionError):
            self.store.renew_lease_with_credential(
                run.run_id, worker_id="worker-expired",
                lease_generation=claim.run.lease_generation,
                lease_token=claim.lease_token, expected_version=claim.run.version,
            )

if __name__ == "__main__":
    unittest.main()
