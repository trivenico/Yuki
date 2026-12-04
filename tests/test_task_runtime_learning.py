"""Task outcome integration tests for consent-aware local learning."""
import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class RecordingExperienceStore:
    def __init__(self, fail=False):
        self.records = []
        self.fail = fail

    def record(self, **kwargs):
        if self.fail:
            raise OSError("learning store unavailable")
        self.records.append(kwargs)
        return True


class TaskRuntimeLearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.temp.name) / "tasks.sqlite3"))
        self.grants = {"task:create", "task:complete", "task:fail"}
        self.experiences = RecordingExperienceStore()
        self.consent = (True, False)
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
            experience_store=self.experiences,
            learning_consent=lambda actor: self.consent,
        )

    def create_and_claim(self, name="workflow"):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="learning-" + name,
            name=name, steps=[{"name": "step", "action": "emit", "argument": "safe"}],
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        return task, claimed

    def test_success_records_only_minimal_signal_with_local_consent(self):
        task, claimed = self.create_and_claim("success")
        result = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={"private": "not copied"},
        )
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(len(self.experiences.records), 1)
        self.assertEqual(self.experiences.records[0], {
            "task_type": "workflow", "outcome": "success",
            "strategy_id": "task_runtime_v1",
            "allow_local_learning": True, "allow_model_training": False,
        })

    def test_training_consent_is_separate_and_never_inferred(self):
        self.consent = (True, False)
        task, claimed = self.create_and_claim("no-training")
        self.runtime.complete(actor_id="alice", task_id=task.task_id,
                               expected_version=claimed.version, worker_id="worker-a", result={})
        self.assertFalse(self.experiences.records[0]["allow_model_training"])

    def test_no_local_consent_records_nothing(self):
        self.consent = (False, True)
        task, claimed = self.create_and_claim("no-local")
        self.runtime.complete(actor_id="alice", task_id=task.task_id,
                               expected_version=claimed.version, worker_id="worker-a", result={})
        self.assertEqual(self.experiences.records, [])

    def test_failure_records_failure_outcome(self):
        task, claimed = self.create_and_claim("failure")
        failed = self.runtime.fail(actor_id="alice", task_id=task.task_id,
                                   expected_version=claimed.version, worker_id="worker-a",
                                   error_code="worker_failed")
        self.assertEqual(failed.state, "failed")
        self.assertEqual(self.experiences.records[0]["outcome"], "failure")

    def test_invalid_or_unavailable_consent_fails_closed(self):
        self.runtime.learning_consent = lambda actor: (1, True)
        task, claimed = self.create_and_claim("invalid-consent")
        self.runtime.complete(actor_id="alice", task_id=task.task_id,
                              expected_version=claimed.version, worker_id="worker-a", result={})
        self.assertEqual(self.experiences.records, [])

    def test_learning_store_failure_does_not_reverse_task_completion(self):
        self.experiences.fail = True
        task, claimed = self.create_and_claim("ledger-failure")
        result = self.runtime.complete(actor_id="alice", task_id=task.task_id,
                                        expected_version=claimed.version, worker_id="worker-a", result={})
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(self.store.get(task.task_id).state, "succeeded")

    def test_missing_learning_configuration_keeps_existing_behavior(self):
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
        )
        task = runtime.enqueue(actor_id="alice", idempotency_key="without-ledger",
                               name="plain", steps=[{"name": "step", "action": "emit", "argument": "safe"}])
        claimed = self.store.claim_next(worker_id="worker-a")
        result = runtime.complete(actor_id="alice", task_id=task.task_id,
                                  expected_version=claimed.version, worker_id="worker-a", result={})
        self.assertEqual(result.state, "succeeded")


if __name__ == "__main__":
    unittest.main()
