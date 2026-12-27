"""Consent-fenced task outcomes use the durable task owner's identity."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class LearningRecorder:
    def __init__(self, *, enabled: bool = True):
        self.enabled = enabled
        self.calls = []

    def consent_state_for_owner(self, owner_id: str) -> dict:
        return {
            "local_learning": self.enabled,
            "model_training": False,
            "consent_epoch": 7,
        }

    def record_task_outcome(self, owner_id: str, outcome: str, **kwargs) -> None:
        self.calls.append((owner_id, outcome, kwargs))


class HostedTaskLearningCompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "tasks.sqlite3"))
        self.learning = LearningRecorder()
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task_id: (
                (actor == "alice" and action == "task:create")
                or (actor == "worker-a" and action == "task:complete")
            ),
            learning_service=self.learning,
            # Mirror trusted host composition: owner identity comes from the
            # persisted workflow, never from the completing worker identity.
            learning_owner_resolver=lambda run: run.owner_id,
            worker_service_actor_ids=("worker-a",),
        )

    def _complete_task(self):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="owner-learning-task",
            name="owner-task", steps=[{
                "name": "work", "action": "emit", "argument": "done",
                "requires_approval": False,
            }],
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertIsNotNone(claimed)
        completed = self.runtime.complete(
            actor_id="worker-a", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a",
            result={"status": "complete"},
        )
        return task, completed

    def test_outcome_is_recorded_for_persisted_owner_not_worker(self):
        task, completed = self._complete_task()
        self.assertEqual(len(self.learning.calls), 1)
        owner_id, outcome, kwargs = self.learning.calls[0]
        self.assertEqual(owner_id, "alice")
        self.assertNotEqual(owner_id, "worker-a")
        self.assertEqual(outcome, "success")
        self.assertEqual(
            kwargs["source_event_id"],
            f"task:{task.task_id}:success:{completed.version}",
        )
        self.assertEqual(kwargs["expected_consent_epoch"], 7)

    def test_disabled_local_learning_records_no_outcome(self):
        self.learning.enabled = False
        self._complete_task()
        self.assertEqual(self.learning.calls, [])


if __name__ == "__main__":
    unittest.main()
