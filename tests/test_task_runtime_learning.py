"""Task outcome integration tests for opt-in metadata-only learning callbacks."""
import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class TaskRuntimeLearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.temp.name) / "tasks.sqlite3"))
        self.grants = {"task:create", "task:complete", "task:fail"}
        self.records = []
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
            experience_recorder=lambda actor, task_type, outcome, strategy: self.records.append(
                (actor, task_type, outcome, strategy)
            ),
        )

    def create_and_claim(self, name):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="learning-" + name,
            name=name, steps=[{"name": "step", "action": "emit", "argument": "safe"}],
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        return task, claimed

    def test_success_records_only_allowlisted_metadata(self):
        task, claimed = self.create_and_claim("success")
        result = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a",
            result={"private": "never forwarded"},
        )
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(self.records, [("alice", "workflow", "success", "task_runtime_v1")])

    def test_failure_records_failure_outcome(self):
        task, claimed = self.create_and_claim("failure")
        failed = self.runtime.fail(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a",
            error_code="worker_failed",
        )
        self.assertEqual(failed.state, "failed")
        self.assertEqual(self.records, [("alice", "workflow", "failure", "task_runtime_v1")])

    def test_callback_failure_never_reverses_committed_task_transition(self):
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
            experience_recorder=lambda *args: (_ for _ in ()).throw(RuntimeError("ledger unavailable")),
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="callback-failure",
            name="callback-failure", steps=[{"name": "step", "action": "emit", "argument": "safe"}],
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        result = runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={},
        )
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(self.store.get(task.task_id).state, "succeeded")

    def test_missing_callback_preserves_existing_behavior(self):
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="without-learning",
            name="without-learning", steps=[{"name": "step", "action": "emit", "argument": "safe"}],
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        result = runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={},
        )
        self.assertEqual(result.state, "succeeded")

    def test_callback_must_be_callable(self):
        with self.assertRaises(TypeError):
            TaskRuntime(self.store, experience_recorder=True)


if __name__ == "__main__":
    unittest.main()
