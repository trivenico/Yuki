import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowConflict, WorkflowRunStore
from learning.service import OwnerLearningService


class TaskRuntimeLearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = WorkflowRunStore(str(self.root / "tasks.sqlite3"))
        self.learning = OwnerLearningService(self.root / "learning")
        self.grants = {"task:create", "task:complete", "task:fail", "task:feedback"}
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


    def _reconciliation_runtime(self, learning_service=None, authorizer=None):
        return TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
            learning_service=learning_service or self.learning,
            learning_reconciliation_authorize=authorizer or (lambda owner: owner == "alice"),
        )

    def test_reconciliation_replays_committed_completion_idempotently(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        runtime = self._reconciliation_runtime()
        task, claimed = self._enqueue_and_claim("learning-replay-idempotent")
        runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        self.assertEqual(self.learning.summary("alice")["total"], 1)
        replay = runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertGreaterEqual(replay["scanned"], 1)
        self.assertEqual(self.learning.summary("alice")["total"], 1)
        second = runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertEqual(second["scanned"], 0)

    def test_reconciliation_replays_committed_failure_idempotently(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        runtime = self._reconciliation_runtime()
        task, claimed = self._enqueue_and_claim("learning-failed-replay-idempotent")
        runtime.fail(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", error_code="provider_failed",
            learning_owner_id="alice",
        )
        self.assertEqual(self.learning.summary("alice")["total"], 1)
        replay = runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertGreaterEqual(replay["scanned"], 1)
        self.assertEqual(self.learning.summary("alice")["total"], 1)
        second = runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertEqual(second["scanned"], 0)

    def test_reconciliation_recovers_learning_write_failure_without_advancing_cursor(self):
        from unittest.mock import patch
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        runtime = self._reconciliation_runtime()
        task, claimed = self._enqueue_and_claim("learning-replay-recovery")
        with patch.object(
            self.learning, "record_task_outcome",
            side_effect=OSError("temporary learning store failure"),
        ):
            completed = runtime.complete(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version,
                expected_lease_generation=claimed.lease_generation,
                worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
            )
            self.assertEqual(completed.state, "succeeded")
            with self.assertRaises(OSError):
                runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 0)
        recovered = runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertEqual(recovered["recorded"], 1)
        self.assertEqual(self.learning.summary("alice")["total"], 1)

    def test_reconciliation_requires_separate_trusted_host_authorization(self):
        runtime = self._reconciliation_runtime(authorizer=lambda _owner: False)
        with self.assertRaises(PermissionError):
            runtime.reconcile_learning_events(actor_id="alice")
        with self.assertRaises(ValueError):
            self._reconciliation_runtime().reconcile_learning_events(
                actor_id="alice", limit=0,
            )


    def test_terminal_task_feedback_is_owner_bound_and_single_submission(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("feedback-owner-bound")
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        feedback = self.runtime.submit_feedback(
            actor_id="alice", task_id=task.task_id, rating=5,
        )
        self.assertTrue(feedback["learning_recorded"])
        self.assertEqual(
            feedback["event_sequence"],
            self.store.list_task_events(task.task_id)[-1].sequence,
        )
        self.assertEqual(self.learning.summary("alice")["total"], 2)
        with self.assertRaises(WorkflowConflict):
            self.runtime.submit_feedback(
                actor_id="alice", task_id=task.task_id, rating=4,
            )
        with self.assertRaises(PermissionError):
            self.runtime.submit_feedback(
                actor_id="bob", task_id=task.task_id, rating=5,
            )

    def test_task_feedback_event_is_replayed_after_learning_store_failure(self):
        from unittest.mock import patch
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        runtime = self._reconciliation_runtime()
        task, claimed = self._enqueue_and_claim("feedback-replay-recovery")
        runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        with patch.object(
            self.learning, "record_user_feedback",
            side_effect=OSError("temporary learning store failure"),
        ):
            feedback = runtime.submit_feedback(
                actor_id="alice", task_id=task.task_id, rating=2,
            )
        self.assertFalse(feedback["learning_recorded"])
        self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 0)
        recovered = runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertEqual(recovered["recorded"], 2)
        self.assertEqual(self.learning.summary("alice")["total"], 2)
        self.assertEqual(
            self.learning.summary("alice")["by_outcome"]["failure"], 1,
        )


    def test_task_strategy_labels_are_validated_and_recorded_as_aggregates(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task_ids = []
        for index in range(2):
            task = self.runtime.enqueue(
                actor_id="alice", idempotency_key=f"strategy-task-{index}",
                name="coding workflow", steps=self.steps,
                learning_task_type="coding",
                learning_strategy_id="plan_then_test",
            )
            claimed = self.store.claim_next(
                worker_id=f"worker-{index}", owner_id="alice",
            )
            self.runtime.complete(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version,
                expected_lease_generation=claimed.lease_generation,
                worker_id=f"worker-{index}", result={"ok": True},
                learning_owner_id="alice",
            )
            task_ids.append(task.task_id)
        recommendation = self.learning.strategy_recommendation(
            "alice", task_type="coding", min_samples=2,
        )
        self.assertEqual(recommendation["strategy_id"], "plan_then_test")
        self.assertEqual(recommendation["sample_count"], 2)
        self.assertTrue(recommendation["recommendation_only"])
        with self.assertRaises(ValueError):
            self.runtime.enqueue(
                actor_id="alice", idempotency_key="invalid-learning-label",
                name="bad", steps=self.steps,
                learning_task_type="coding",
            )
        self.runtime.enqueue(
            actor_id="alice", idempotency_key="learning-label-conflict",
            name="coding workflow", steps=self.steps,
            learning_task_type="coding", learning_strategy_id="plan_first",
        )
        with self.assertRaises(WorkflowConflict):
            self.runtime.enqueue(
                actor_id="alice", idempotency_key="learning-label-conflict",
                name="coding workflow", steps=self.steps,
                learning_task_type="coding", learning_strategy_id="direct_edit",
            )

    def test_feedback_uses_persisted_task_family(self):
        from unittest.mock import patch
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="strategy-feedback-family",
            name="coding workflow", steps=self.steps,
            learning_task_type="coding", learning_strategy_id="plan_then_test",
        )
        claimed = self.store.claim_next(worker_id="worker-feedback", owner_id="alice")
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-feedback", result={"ok": True},
            learning_owner_id="alice",
        )
        with patch.object(
            self.learning, "record_user_feedback", wraps=self.learning.record_user_feedback,
        ) as record:
            result = self.runtime.submit_feedback(
                actor_id="alice", task_id=task.task_id, rating=5,
            )
        self.assertEqual(completed.state, "succeeded")
        self.assertTrue(result["learning_recorded"])
        self.assertEqual(record.call_args.kwargs["task_type"], "coding")
        self.assertEqual(result["strategy_id"], "plan_then_test")

    def test_strategy_outcome_replay_uses_persisted_task_labels(self):
        from unittest.mock import patch
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="strategy-replay",
            name="coding workflow", steps=self.steps,
            learning_task_type="coding", learning_strategy_id="plan_then_test",
        )
        claimed = self.store.claim_next(worker_id="worker-a", owner_id="alice")
        with patch.object(
            self.learning, "record_strategy_outcome",
            side_effect=OSError("temporary strategy ledger failure"),
        ):
            completed = self.runtime.complete(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version,
                expected_lease_generation=claimed.lease_generation,
                worker_id="worker-a", result={"ok": True},
                learning_owner_id="alice",
            )
        self.assertEqual(completed.state, "succeeded")
        recovered = self._reconciliation_runtime().reconcile_learning_events(
            actor_id="alice", limit=100,
        )
        self.assertEqual(recovered["recorded"], 1)
        recommendation = self.learning.strategy_recommendation(
            "alice", task_type="coding", min_samples=2,
        )
        self.assertIsNone(recommendation)
        performance = self.learning._experience_store_for_owner("alice").strategy_performance("coding")
        self.assertEqual(performance[0]["strategy_id"], "plan_then_test")
        self.assertEqual(performance[0]["sample_count"], 1)


if __name__ == "__main__":
    unittest.main()
