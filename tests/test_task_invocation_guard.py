import unittest
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.task_invocation_guard import TaskInvocationGuard, TaskInvocationPolicy


class TrustedPolicy:
    def authorize_tool(self, name):
        return name == "read"


class TaskInvocationGuardTests(unittest.TestCase):
    def make_guard(self, **overrides):
        runtime = object.__new__(TaskRuntime)
        record = SimpleNamespace(
            task_id="task-1",
            state="running",
            lease_owner="worker-1",
            attempts=2,
            lease_expires_at=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
        )
        runtime.get = lambda **_kwargs: record
        args = {
            "runtime": runtime,
            "service_actor_id": "yuki-service",
            "task_id": "task-1",
            "worker_id": "worker-1",
            "expected_attempts": 2,
        }
        args.update(overrides)
        return TaskInvocationGuard(**args), record

    def test_uses_real_task_runtime_claim_record_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            allowed_task_ids = set()

            def authorize(actor_id, action, task_id):
                if actor_id != "yuki-service":
                    return False
                if action == "task:create":
                    return True
                return action == "task:read" and task_id in allowed_task_ids

            runtime = TaskRuntime(
                WorkflowRunStore(str(Path(directory) / "tasks.sqlite3")),
                authorize=authorize,
            )
            created = runtime.enqueue(
                actor_id="yuki-service",
                idempotency_key="guard-contract-test",
                name="agent-worker-1-task",
                steps=[{
                    "name": "emit",
                    "action": "emit",
                    "argument": "bounded task input",
                    "requires_approval": False,
                }],
            )
            allowed_task_ids.add(created.task_id)
            claimed = runtime.store.claim_next(worker_id="worker-1")
            self.assertIsNotNone(claimed)
            guard = TaskInvocationGuard(
                runtime,
                service_actor_id="yuki-service",
                task_id=claimed.run_id,
                worker_id="worker-1",
                expected_attempts=claimed.attempts,
            )
            self.assertIs(guard(), True)
            denied = TaskInvocationGuard(
                runtime,
                service_actor_id="unauthorized-service",
                task_id=claimed.run_id,
                worker_id="worker-1",
                expected_attempts=claimed.attempts,
            )
            self.assertIs(denied(), False)

    def test_allows_only_original_live_claim(self):
        guard, _ = self.make_guard()
        self.assertIs(guard(), True)

    def test_denies_cancelled_or_reclaimed_or_expired_task(self):
        for field, value in (
            ("state", "cancelled"),
            ("lease_owner", "worker-2"),
            ("attempts", 3),
            ("lease_expires_at", (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()),
        ):
            guard, record = self.make_guard()
            setattr(record, field, value)
            self.assertIs(guard(), False)

    def test_denies_unreadable_runtime_and_cancellation(self):
        guard, _ = self.make_guard(cancellation_requested=lambda: True)
        self.assertIs(guard(), False)
        guard, _ = self.make_guard()
        guard._runtime.get = lambda **_kwargs: (_ for _ in ()).throw(OSError("db unavailable"))
        self.assertIs(guard(), False)

    def test_falsey_callable_cancellation_probe_is_not_discarded(self):
        class FalseyCancellationProbe:
            def __bool__(self):
                return False

            def __call__(self):
                return True

        guard, _ = self.make_guard(
            cancellation_requested=FalseyCancellationProbe()
        )
        self.assertIs(guard(), False)

    def test_indeterminate_cancellation_state_fails_closed(self):
        for callback in (
            lambda: None,
            lambda: 0,
            lambda: "false",
            lambda: (_ for _ in ()).throw(RuntimeError("cancel source unavailable")),
        ):
            guard, _ = self.make_guard(cancellation_requested=callback)
            self.assertIs(guard(), False)

    def test_policy_rechecks_fence_for_each_tool_authorization(self):
        guard, _ = self.make_guard()
        policy = TaskInvocationPolicy(guard, TrustedPolicy())
        self.assertIs(policy.authorize_tool("read"), True)
        self.assertIs(policy.authorize_tool("write"), False)

    def test_policy_fails_closed_after_claim_is_lost(self):
        guard, record = self.make_guard()
        policy = TaskInvocationPolicy(guard, TrustedPolicy())
        self.assertIs(policy.authorize_tool("read"), True)
        record.lease_owner = "replacement-worker"
        self.assertIs(policy.authorize_tool("read"), False)


if __name__ == "__main__":
    unittest.main()
