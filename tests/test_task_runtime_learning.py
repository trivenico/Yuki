import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from learning.service import OwnerLearningService


class TaskRuntimeLearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = WorkflowRunStore(str(self.root / "tasks.sqlite3"))
        self.learning = OwnerLearningService(self.root / "learning")
        self.grants = {"task:create", "task:complete", "task:fail"}
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
            learning_service=self.learning,
        )
        self.steps = [{"name": "review", "action": "emit", "argument": "private payload",
                       "requires_approval": False}]

    def tearDown(self):
        self.temp.cleanup()

    def _enqueue_and_claim(self, key):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key=key, name="workflow",
            steps=self.steps,
        )
        claimed = self.store.claim_next(worker_id="worker-a", owner_id="alice")
        self.assertEqual(claimed.run_id, task.task_id)
        return task, claimed

    def test_completed_task_records_only_minimal_signal_after_consent(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("learning-success")
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
            result={"secret_result": "must not enter learning ledger"},
            learning_owner_id="alice",
        )
        self.assertEqual(completed.state, "succeeded")
        summary = self.learning.summary("alice")
        self.assertEqual(summary["by_task_type"]["workflow"]["success"], 1)
        ledger = next((self.root / "learning" / "owners").glob("*/experiences.json"))
        raw = ledger.read_text(encoding="utf-8")
        self.assertNotIn("private payload", raw)
        self.assertNotIn("must not enter learning ledger", raw)

    def test_learning_owner_must_match_persisted_task_owner(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("learning-owner-binding")
        with self.assertRaises(PermissionError):
            self.runtime.complete(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
                result={"ok": True}, learning_owner_id="bob",
            )
        self.assertEqual(self.store.get(task.task_id).state, "running")
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
            result={"ok": True}, learning_owner_id="alice",
        )
        self.assertEqual(completed.state, "succeeded")
        self.assertEqual(self.learning.summary("alice")["total"], 1)
        self.assertEqual(self.learning.summary("bob")["total"], 0)

    def test_failed_task_is_not_recorded_without_local_consent(self):
        task, claimed = self._enqueue_and_claim("learning-failure")
        failed = self.runtime.fail(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-a",
            error_code="provider_failed", learning_owner_id="alice",
        )
        self.assertEqual(failed.state, "failed")
        self.assertEqual(self.learning.summary("alice")["total"], 0)

    def test_learning_failure_does_not_reverse_committed_task_transition(self):
        class BrokenLearning:
            def record_task_outcome(self, owner_id, outcome):
                raise OSError("learning store unavailable")

        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
            learning_service=BrokenLearning(),
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="learning-side-effect",
            name="workflow", steps=self.steps,
        )
        claimed = self.store.claim_next(worker_id="worker-b", owner_id="alice")
        completed = runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, expected_lease_generation=claimed.lease_generation, worker_id="worker-b",
            result={"ok": True}, learning_owner_id="alice",
        )
        self.assertEqual(completed.state, "succeeded")


if __name__ == "__main__":
    unittest.main()
