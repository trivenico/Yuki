"""Owner-resolved, post-commit task learning integration tests."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from learning.service import OwnerLearningService


class TaskRuntimeLearningIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workflow_store = WorkflowRunStore(
            str(Path(self.temp.name) / "tasks.sqlite3")
        )
        self.learning = OwnerLearningService(Path(self.temp.name) / "learning")
        self.learning.set_consent(
            "task-owner", local_learning=True, model_training=False, confirm=True,
        )
        self.runtime = TaskRuntime(
            self.workflow_store,
            authorize=lambda actor, action, task: (
                ((actor == "worker" and action in {"task:create", "task:complete", "task:fail"})
                or (actor in {"task-owner", "other-owner"} and action == "task:learning:reconcile"))
            ),
            learning_service=self.learning,
            # The worker identity is deliberately different from the owner.
            # Production hosts must resolve this from trusted persisted task metadata.
            learning_owner_resolver=lambda run: "task-owner",
        )

    def _claimed(self, name):
        task = self.runtime.enqueue(
            actor_id="worker",
            idempotency_key=f"learning:{name}",
            name=name,
            steps=[{"name": "step", "action": "emit", "argument": "safe"}],
        )
        claimed = self.workflow_store.claim_next(worker_id="worker-a")
        self.assertIsNotNone(claimed)
        return task, claimed

    def test_success_is_recorded_after_task_commit_under_resolved_owner(self):
        task, claimed = self._claimed("successful")
        completed = self.runtime.complete(
            actor_id="worker", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a",
            result={"private": "not copied"},
        )
        self.assertEqual(completed.state, "succeeded")
        self.assertEqual(self.learning.summary("task-owner")["total"], 1)
        self.assertEqual(self.learning.summary("worker")["total"], 0)

    def test_failure_is_recorded_after_task_commit_under_resolved_owner(self):
        task, claimed = self._claimed("failed")
        failed = self.runtime.fail(
            actor_id="worker", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a",
            error_code="worker_failed",
        )
        self.assertEqual(failed.state, "failed")
        self.assertEqual(
            self.learning.summary("task-owner")["by_outcome"]["failure"], 1,
        )

    def test_reconciliation_recovers_failed_task_outcome(self):
        task, claimed = self._claimed("reconcile-failure")
        with patch.object(
            OwnerLearningService, "record_task_outcome",
            side_effect=OSError("temporary ledger outage"),
        ):
            failed = self.runtime.fail(
                actor_id="worker", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a",
                error_code="worker_failed",
            )
        self.assertEqual(failed.state, "failed")
        self.assertEqual(self.learning.summary("task-owner")["total"], 0)

        result = self.runtime.reconcile_learning_events(actor_id="task-owner", limit=10)
        self.assertEqual(result["recorded"], 1)
        self.assertEqual(self.learning.summary("task-owner")["by_outcome"]["failure"], 1)

    def test_learning_failure_does_not_reverse_committed_task(self):
        task, claimed = self._claimed("ledger-error")
        with patch.object(
            OwnerLearningService, "record_task_outcome",
            side_effect=OSError("ledger unavailable"),
        ):
            completed = self.runtime.complete(
                actor_id="worker", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a", result={},
            )
        self.assertEqual(completed.state, "succeeded")
        self.assertEqual(self.workflow_store.get(task.task_id).state, "succeeded")

    def test_owner_resolver_failure_fails_closed_without_blocking_task(self):
        self.runtime.learning_owner_resolver = lambda run: (_ for _ in ()).throw(
            RuntimeError("owner lookup unavailable")
        )
        task, claimed = self._claimed("owner-resolution-error")
        completed = self.runtime.complete(
            actor_id="worker", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={},
        )
        self.assertEqual(completed.state, "succeeded")
        self.assertEqual(self.learning.summary("task-owner")["total"], 0)


    def test_reconciliation_recovers_post_commit_learning_failure_and_is_idempotent(self):
        task, claimed = self._claimed("reconcile-success")
        with patch.object(
            OwnerLearningService, "record_task_outcome",
            side_effect=OSError("temporary ledger outage"),
        ):
            completed = self.runtime.complete(
                actor_id="worker", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a", result={},
            )
        self.assertEqual(completed.state, "succeeded")
        self.assertEqual(self.learning.summary("task-owner")["total"], 0)

        result = self.runtime.reconcile_learning_events(actor_id="task-owner", limit=10)
        self.assertEqual(result["recorded"], 1)
        self.assertEqual(result["skipped"], 1)  # task.created is not a learning signal
        self.assertEqual(self.learning.summary("task-owner")["total"], 1)

        repeated = self.runtime.reconcile_learning_events(actor_id="task-owner", limit=10)
        self.assertEqual(repeated["scanned"], 0)
        self.assertEqual(self.learning.summary("task-owner")["total"], 1)

    def test_failed_reconciliation_does_not_advance_cursor(self):
        task, claimed = self._claimed("reconcile-retry")
        with patch.object(
            OwnerLearningService, "record_task_outcome",
            side_effect=OSError("temporary ledger outage"),
        ):
            self.runtime.complete(
                actor_id="worker", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a", result={},
            )
            with self.assertRaisesRegex(RuntimeError, "learning_event_recording_failed"):
                self.runtime.reconcile_learning_events(actor_id="task-owner", limit=10)
        self.assertEqual(self.workflow_store.get_learning_reconciliation_cursor("task-owner"), 0)

        result = self.runtime.reconcile_learning_events(actor_id="task-owner", limit=10)
        self.assertEqual(result["recorded"], 1)
        self.assertEqual(self.learning.summary("task-owner")["total"], 1)


    def test_reconciliation_keeps_owner_ledgers_isolated(self):
        self.learning.set_consent(
            "other-owner", local_learning=True, model_training=False, confirm=True,
        )
        self.runtime.learning_owner_resolver = (
            lambda run: "other-owner" if run.workflow_name == "other-owner-task" else "task-owner"
        )
        other_task, other_claimed = self._claimed("other-owner-task")
        target_task, target_claimed = self._claimed("target-owner-task")

        with patch.object(
            OwnerLearningService, "record_task_outcome",
            side_effect=OSError("defer immediate learning"),
        ):
            self.runtime.complete(
                actor_id="worker", task_id=other_task.task_id,
                expected_version=other_claimed.version, worker_id="worker-a", result={},
            )
            self.runtime.complete(
                actor_id="worker", task_id=target_task.task_id,
                expected_version=target_claimed.version, worker_id="worker-a", result={},
            )

        target_result = self.runtime.reconcile_learning_events(actor_id="task-owner")
        self.assertEqual(target_result["recorded"], 1)
        self.assertEqual(self.learning.summary("task-owner")["total"], 1)
        self.assertEqual(self.learning.summary("other-owner")["total"], 0)

        other_result = self.runtime.reconcile_learning_events(actor_id="other-owner")
        self.assertEqual(other_result["recorded"], 1)
        self.assertEqual(self.learning.summary("other-owner")["total"], 1)


    def test_task_completed_without_consent_is_not_backfilled_after_reenable(self):
        self.learning.set_consent(
            "task-owner", local_learning=False, model_training=False, confirm=True,
        )
        task, claimed = self._claimed("consent-disabled-at-completion")
        completed = self.runtime.complete(
            actor_id="worker", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={},
        )
        self.assertEqual(completed.state, "succeeded")
        self.learning.set_consent(
            "task-owner", local_learning=True, model_training=False, confirm=True,
        )
        result = self.runtime.reconcile_learning_events(actor_id="task-owner")
        self.assertEqual(result["recorded"], 0)
        self.assertEqual(self.learning.summary("task-owner")["total"], 0)

    def test_reconciliation_owner_resolution_failure_hides_details_and_keeps_cursor(self):
        task, claimed = self._claimed("reconcile-owner-resolution-failure")
        with patch.object(
            OwnerLearningService, "record_task_outcome",
            side_effect=OSError("defer immediate learning"),
        ):
            self.runtime.complete(
                actor_id="worker", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a", result={},
            )

        self.runtime.learning_owner_resolver = lambda run: (_ for _ in ()).throw(
            RuntimeError("sensitive owner id and identity-provider response")
        )
        with self.assertRaisesRegex(RuntimeError, "learning_owner_resolution_failed") as raised:
            self.runtime.reconcile_learning_events(actor_id="task-owner", limit=10)

        self.assertNotIn("sensitive owner id", str(raised.exception))
        self.assertTrue(raised.exception.__suppress_context__)
        self.assertEqual(
            self.workflow_store.get_learning_reconciliation_cursor("task-owner"), 0,
        )

    def test_reconciliation_requires_dedicated_maintenance_authorization(self):
        task, claimed = self._claimed("reconcile-auth")
        self.runtime.complete(
            actor_id="worker", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={},
        )
        self.runtime.authorize = lambda actor, action, resource: False
        with self.assertRaisesRegex(PermissionError, "not authorized"):
            self.runtime.reconcile_learning_events(actor_id="task-owner")
        self.assertEqual(self.workflow_store.get_learning_reconciliation_cursor("task-owner"), 0)

    def test_learning_service_requires_trusted_owner_resolver_pair(self):
        with self.assertRaisesRegex(TypeError, "supplied together"):
            TaskRuntime(self.workflow_store, learning_service=self.learning)

    def test_consent_revocation_between_commit_and_learning_write_is_fenced(self):
        task, claimed = self._claimed("consent-race")
        original_record = self.learning.record_task_outcome

        def revoke_before_record(*args, **kwargs):
            self.learning.set_consent(
                "task-owner", local_learning=False, model_training=False, confirm=True,
            )
            return original_record(*args, **kwargs)

        with patch.object(
            self.learning, "record_task_outcome", side_effect=revoke_before_record,
        ):
            completed = self.runtime.complete(
                actor_id="worker", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a", result={},
            )

        self.assertEqual(completed.state, "succeeded")
        self.assertEqual(self.learning.summary("task-owner")["total"], 0)
        self.learning.set_consent(
            "task-owner", local_learning=True, model_training=False, confirm=True,
        )
        reconciled = self.runtime.reconcile_learning_events(actor_id="task-owner")
        self.assertEqual(reconciled["recorded"], 0)
        self.assertEqual(self.learning.summary("task-owner")["total"], 0)


    def test_reconciliation_skips_other_owner_events_before_resolving_identity(self):
        task, claimed = self._claimed("other-owner-fast-filter")
        self.runtime.complete(
            actor_id="worker", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={},
        )
        resolver_calls = []
        self.runtime.learning_owner_resolver = lambda run: resolver_calls.append(run.run_id)
        result = self.runtime.reconcile_learning_events(actor_id="unrelated-owner")
        self.assertEqual(result["recorded"], 0)
        self.assertEqual(resolver_calls, [])
        self.assertGreaterEqual(result["skipped"], 1)
        self.assertEqual(self.learning.summary("unrelated-owner")["total"], 0)

    def test_reconciliation_skips_nonterminal_events_without_owner_resolution(self):
        self._claimed("nonterminal-fast-filter")
        self.runtime.learning_owner_resolver = lambda run: (_ for _ in ()).throw(
            RuntimeError("resolver must not run for nonterminal events")
        )
        result = self.runtime.reconcile_learning_events(actor_id="task-owner")
        self.assertGreaterEqual(result["scanned"], 1)
        self.assertEqual(result["recorded"], 0)
        self.assertEqual(result["skipped"], result["scanned"])


if __name__ == "__main__":
    unittest.main()
