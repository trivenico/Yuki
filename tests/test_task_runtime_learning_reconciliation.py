"""Crash-recovery tests for consent-fenced task outcome reconciliation."""
import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class LearningService:
    def __init__(self):
        self.epoch = 7
        self.local_learning = True
        self.fail_writes = False
        self.records = {}

    def consent_state_for_owner(self, owner_id):
        if owner_id != "alice":
            raise AssertionError("unexpected owner lookup")
        return {
            "local_learning": self.local_learning,
            "consent_epoch": self.epoch,
        }

    def record_task_outcome(
        self, owner_id, outcome, *, source_event_id, expected_consent_epoch,
    ):
        if self.fail_writes:
            raise OSError("injected learning ledger outage")
        if owner_id != "alice" or expected_consent_epoch != self.epoch:
            return False
        existing = self.records.get(source_event_id)
        if existing is not None and existing != (owner_id, outcome):
            raise ValueError("conflicting event replay")
        self.records[source_event_id] = (owner_id, outcome)
        return True


class TaskRuntimeLearningReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.temp.name) / "tasks.sqlite3"))
        self.learning = LearningService()
        self.grants = {
            "task:create", "task:complete", "task:fail",
            "task:learning:reconcile",
        }
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice" and action in self.grants
            ),
            learning_service=self.learning,
            learning_owner_resolver=lambda run: run.owner_id,
        )

    def complete_task(self, key="task"):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key=key, name=key,
            steps=[{"name": "work", "action": "emit", "argument": "safe"}],
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        return self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a",
            result={"private_result": "not copied into learning"},
        )

    def test_reconciliation_is_idempotent_after_direct_write(self):
        self.complete_task()
        first = self.runtime.reconcile_learning_events(actor_id="alice")
        second = self.runtime.reconcile_learning_events(actor_id="alice")
        self.assertEqual(first["recorded"], 1)
        self.assertEqual(second["scanned"], 0)
        self.assertEqual(len(self.learning.records), 1)
        self.assertTrue(next(iter(self.learning.records)).startswith("task:"))

    def test_failed_learning_write_does_not_advance_cursor(self):
        self.complete_task()
        self.learning.fail_writes = True
        with self.assertRaisesRegex(RuntimeError, "learning_event_recording_failed"):
            self.runtime.reconcile_learning_events(actor_id="alice")
        self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 0)
        self.learning.fail_writes = False
        result = self.runtime.reconcile_learning_events(actor_id="alice")
        self.assertEqual(result["recorded"], 1)

    def test_revoked_or_changed_consent_is_not_backfilled(self):
        self.complete_task()
        self.learning.epoch += 1
        result = self.runtime.reconcile_learning_events(actor_id="alice")
        self.assertEqual(result["recorded"], 0)
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(self.learning.records, {})

    def test_reconciliation_requires_dedicated_maintenance_permission(self):
        self.complete_task()
        with self.assertRaises(PermissionError):
            self.runtime.reconcile_learning_events(actor_id="mallory")
        self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 0)

    def test_learning_service_and_owner_resolver_must_be_configured_together(self):
        with self.assertRaises(TypeError):
            TaskRuntime(self.store, learning_service=self.learning)


if __name__ == "__main__":
    unittest.main()
