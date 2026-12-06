import tempfile
import unittest
from pathlib import Path

from automation.task_lease_guard import TaskLeaseGuard
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class TaskLeaseGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "leases.sqlite3"))
        owner_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action == "task:create",
        )
        self.task = owner_runtime.enqueue(
            actor_id="alice",
            idempotency_key="lease-guard-task",
            name="bounded-coding-check",
            steps=[{
                "name": "run-checks",
                "action": "emit",
                "argument": "run approved checks",
                "requires_approval": False,
            }],
        )
        self.claimed = self.store.claim_next(worker_id="worker-a", lease_seconds=30)
        self.assertIsNotNone(self.claimed)
        self.worker_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "worker-a" and action in {"task:read", "task:lease:renew"}
            ),
        )

    def test_guard_renews_owned_task_lease_with_compare_and_swap(self):
        before = self.store.get(self.task.task_id)
        guard = TaskLeaseGuard(
            self.worker_runtime,
            actor_id="worker-a",
            task_id=self.task.task_id,
            worker_id="worker-a",
            expected_owner_id="alice",
            lease_seconds=60,
            renew_before_seconds=60 - 1,
        )
        self.assertFalse(guard())
        after = self.store.get(self.task.task_id)
        self.assertGreater(after.version, before.version)
        self.assertEqual(after.lease_owner, "worker-a")

    def test_guard_stops_when_task_is_cancelled(self):
        current = self.store.get(self.task.task_id)
        self.store.transition(
            self.task.task_id,
            expected_version=current.version,
            to_state="cancelled",
        )
        guard = TaskLeaseGuard(
            self.worker_runtime,
            actor_id="worker-a",
            task_id=self.task.task_id,
            worker_id="worker-a",
            expected_owner_id="alice",
        )
        self.assertTrue(guard())

    def test_guard_stops_on_owner_mismatch_or_missing_authorization(self):
        wrong_owner = TaskLeaseGuard(
            self.worker_runtime,
            actor_id="worker-a",
            task_id=self.task.task_id,
            worker_id="worker-a",
            expected_owner_id="mallory",
        )
        self.assertTrue(wrong_owner())
        denied_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: False,
        )
        denied = TaskLeaseGuard(
            denied_runtime,
            actor_id="worker-a",
            task_id=self.task.task_id,
            worker_id="worker-a",
            expected_owner_id="alice",
        )
        self.assertTrue(denied())

    def test_guard_stops_when_lease_renewal_is_not_authorized(self):
        before = self.store.get(self.task.task_id)
        read_only_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "worker-a" and action == "task:read"
            ),
        )
        guard = TaskLeaseGuard(
            read_only_runtime,
            actor_id="worker-a",
            task_id=self.task.task_id,
            worker_id="worker-a",
            expected_owner_id="alice",
            lease_seconds=60,
            renew_before_seconds=60 - 1,
        )
        # The read succeeds, but renewal is denied. Execution must stop.
        self.assertTrue(guard())
        after = self.store.get(self.task.task_id)
        self.assertEqual(after.version, before.version)
        self.assertEqual(after.lease_expires_at, before.lease_expires_at)


if __name__ == "__main__":
    unittest.main()
