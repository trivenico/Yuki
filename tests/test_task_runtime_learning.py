import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowConflict, WorkflowRunStore, WorkflowTransitionError
from learning.service import OwnerLearningService


class TaskRuntimeLearningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = WorkflowRunStore(str(self.root / "tasks.sqlite3"))
        self.learning = OwnerLearningService(self.root / "learning")
        self.grants = {"task:create", "task:complete", "task:fail", "task:feedback", "learning:reconcile"}
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor in {"alice", "bob"} and action in self.grants,
            learning_service=self.learning,
            learning_reconciliation_authorize=lambda owner: owner == "alice",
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

    def test_completion_learning_replay_uses_durable_event_identity(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("learning-idempotent-event")
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        event_id = f"{task.task_id}:completed:{completed.version}"
        self.learning.record_task_outcome("alice", "success", source_event_id=event_id)
        self.learning.record_task_outcome("alice", "success", source_event_id=event_id)
        self.assertEqual(self.learning.summary("alice")["total"], 1)


    def test_reconciler_requires_explicit_learning_reconcile_permission(self):
        denied = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: True,
            learning_service=self.learning,
        )
        with self.assertRaises(PermissionError):
            denied.reconcile_learning_events(actor_id="alice")

    def test_reconciler_uses_separate_host_maintenance_authority(self):
        calls = []
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: True,
            learning_service=self.learning,
            learning_reconciliation_authorize=lambda owner: calls.append(owner) or owner == "alice",
        )
        result = runtime.reconcile_learning_events(actor_id="alice")
        self.assertEqual(calls, ["alice"])
        self.assertEqual(result["scanned"], 0)
        with self.assertRaises(PermissionError):
            runtime.reconcile_learning_events(actor_id="bob")

    def test_reconciler_maintenance_authorizer_exception_fails_closed(self):
        def broken(_owner):
            raise OSError("maintenance identity unavailable")
        runtime = TaskRuntime(
            self.store, learning_service=self.learning,
            learning_reconciliation_authorize=broken,
        )
        with self.assertRaises(PermissionError):
            runtime.reconcile_learning_events(actor_id="alice")

    def test_reconciler_recovers_missing_completion_and_is_idempotent(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("learning-reconcile")
        completed = self.store.transition_with_event(
            task.task_id, expected_version=claimed.version, to_state="succeeded",
            result={"private": "must not be copied"}, event_kind="task.completed",
            actor_id="worker-a", event_payload={"state_version": claimed.version + 1},
            expected_lease_owner="worker-a",
            expected_lease_generation=claimed.lease_generation,
        )
        first = self.runtime.reconcile_learning_events(actor_id="alice", limit=100)
        second = self.runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertGreaterEqual(first["recorded"], 1)
        self.assertEqual(second["scanned"], 0)
        self.assertEqual(second["recorded"], 0)
        self.assertEqual(self.learning.summary("alice")["total"], 1)
        ledger = next((self.root / "learning" / "owners").glob("*/experiences.json"))
        self.assertNotIn("must not be copied", ledger.read_text(encoding="utf-8"))

    def test_reconciler_persists_stable_source_identity_from_terminal_event(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("learning-source-event-provenance")
        completed = self.store.transition_with_event(
            task.task_id, expected_version=claimed.version, to_state="succeeded",
            result={"private": "never copy"}, event_kind="task.completed",
            actor_id="worker-a",
            event_payload={"state_version": claimed.version + 1},
            expected_lease_owner="worker-a",
            expected_lease_generation=claimed.lease_generation,
        )
        result = self.runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertEqual(result["recorded"], 1)
        ledger = next((self.root / "learning" / "owners").glob("*/experiences.json"))
        import json
        data = json.loads(ledger.read_text(encoding="utf-8"))
        self.assertEqual(len(data["records"]), 1)
        self.assertEqual(
            data["records"][0]["source_event_id"],
            f"{task.task_id}:completed:{completed.version}",
        )
        self.assertNotIn("never copy", ledger.read_text(encoding="utf-8"))

    def test_reconciler_does_not_advance_cursor_when_learning_write_fails(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("learning-retry-after-write-failure")
        self.store.transition_with_event(
            task.task_id, expected_version=claimed.version, to_state="succeeded",
            result={"ok": True}, event_kind="task.completed", actor_id="worker-a",
            event_payload={"state_version": claimed.version + 1},
            expected_lease_owner="worker-a",
            expected_lease_generation=claimed.lease_generation,
        )
        original = self.learning.record_task_outcome
        calls = {"count": 0}

        def fail_once(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("temporary learning ledger failure")
            return original(*args, **kwargs)

        from unittest.mock import patch
        with patch.object(self.learning, "record_task_outcome", side_effect=fail_once):
            with self.assertRaises(OSError):
                self.runtime.reconcile_learning_events(actor_id="alice", limit=100)
            self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 0)
            retried = self.runtime.reconcile_learning_events(actor_id="alice", limit=100)

        self.assertEqual(retried["recorded"], 1)
        self.assertGreater(self.store.get_learning_reconciliation_cursor("alice"), 0)
        self.assertEqual(self.learning.summary("alice")["total"], 1)

    def test_feedback_event_recovers_after_learning_write_failure(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("learning-feedback-recovery")
        self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        # Consume the completion event first so this test isolates feedback.
        self.runtime.reconcile_learning_events(actor_id="alice", limit=100)

        from unittest.mock import patch
        with patch.object(
            self.learning, "record_user_feedback",
            side_effect=OSError("temporary preference ledger failure"),
        ):
            submitted = self.runtime.submit_feedback(
                actor_id="alice", task_id=task.task_id, rating=2, corrected=True,
            )
        self.assertFalse(submitted["learning_recorded"])
        self.assertEqual(self.learning.summary("alice")["by_outcome"].get("user_corrected", 0), 0)

        recovered = self.runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertEqual(recovered["recorded"], 1)
        self.assertEqual(self.learning.summary("alice")["by_outcome"]["user_corrected"], 1)
        replay = self.runtime.reconcile_learning_events(actor_id="alice", limit=100)
        self.assertEqual(replay["scanned"], 0)
        self.assertEqual(self.learning.summary("alice")["by_outcome"]["user_corrected"], 1)

    def test_reconciler_cursor_is_owner_scoped_and_compare_and_swap(self):
        self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 0)
        self.assertEqual(
            self.store.advance_learning_reconciliation_cursor(
                "alice", expected_event_id=0, next_event_id=12,
            ), 12,
        )
        self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 12)
        self.assertEqual(self.store.get_learning_reconciliation_cursor("bob"), 0)
        with self.assertRaises(WorkflowConflict):
            self.store.advance_learning_reconciliation_cursor(
                "alice", expected_event_id=0, next_event_id=20,
            )

    def test_reconciler_is_owner_scoped_and_validates_page_bounds(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        self.learning.set_consent(
            "bob", local_learning=True, model_training=False, confirm=True,
        )
        task, claimed = self._enqueue_and_claim("learning-owner-reconcile")
        self.store.transition_with_event(
            task.task_id, expected_version=claimed.version, to_state="succeeded",
            result={"ok": True}, event_kind="task.completed", actor_id="worker-a",
            event_payload={"state_version": claimed.version + 1},
            expected_lease_owner="worker-a",
            expected_lease_generation=claimed.lease_generation,
        )
        # This private deployment's host maintenance authority is bound to
        # the configured owner only; another owner cannot invoke reconciliation.
        with self.assertRaises(PermissionError):
            self.runtime.reconcile_learning_events(actor_id="bob")
        self.assertEqual(self.learning.summary("bob")["total"], 0)
        with self.assertRaises(ValueError):
            self.runtime.reconcile_learning_events(actor_id="alice", limit=0)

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


    def test_strategy_metadata_is_attributed_after_completion(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="strategy-success",
            name="coding-workflow", steps=self.steps,
            learning_task_type="coding", learning_strategy_id="plan_first",
        )
        claimed = self.store.claim_next(worker_id="worker-a", owner_id="alice")
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        self.assertEqual(completed.state, "succeeded")
        recommendation = self.learning.strategy_recommendation(
            "alice", task_type="coding", min_samples=2,
        )
        self.assertIsNone(recommendation)
        # A second completed run supplies the minimum independent evidence.
        task2 = self.runtime.enqueue(
            actor_id="alice", idempotency_key="strategy-success-2",
            name="coding-workflow", steps=self.steps,
            learning_task_type="coding", learning_strategy_id="plan_first",
        )
        claimed2 = self.store.claim_next(worker_id="worker-a", owner_id="alice")
        self.runtime.complete(
            actor_id="alice", task_id=task2.task_id,
            expected_version=claimed2.version,
            expected_lease_generation=claimed2.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        recommendation = self.learning.strategy_recommendation(
            "alice", task_type="coding", min_samples=2,
        )
        self.assertEqual(recommendation["strategy_id"], "plan_first")
        self.assertEqual(recommendation["outcomes"]["success"], 2)

    def test_strategy_metadata_is_validated_and_idempotency_bound(self):
        with self.assertRaises(ValueError):
            self.runtime.enqueue(
                actor_id="alice", idempotency_key="bad-strategy",
                name="workflow", steps=self.steps,
                learning_task_type="coding",
            )
        with self.assertRaises(ValueError):
            self.runtime.enqueue(
                actor_id="alice", idempotency_key="bad-strategy-type",
                name="workflow", steps=self.steps,
                learning_task_type=["coding"], learning_strategy_id="plan_first",
            )
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="strategy-conflict",
            name="workflow", steps=self.steps,
            learning_task_type="coding", learning_strategy_id="plan_first",
        )
        from automation.workflow_store import WorkflowConflict
        with self.assertRaises(WorkflowConflict):
            self.runtime.enqueue(
                actor_id="alice", idempotency_key="strategy-conflict",
                name="workflow", steps=self.steps,
                learning_task_type="coding", learning_strategy_id="direct_edit",
            )

    def test_explicit_feedback_is_owner_bound_terminal_and_single_use(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="feedback-task",
            name="coding-workflow", steps=self.steps,
            learning_task_type="coding", learning_strategy_id="plan_first",
        )
        claimed = self.store.claim_next(worker_id="worker-a", owner_id="alice")
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        feedback = self.runtime.submit_feedback(
            actor_id="alice", task_id=task.task_id, rating=2, corrected=True,
        )
        self.assertTrue(feedback["learning_recorded"])
        self.assertEqual(feedback["strategy_id"], "plan_first")
        summary = self.learning.summary("alice")
        self.assertEqual(summary["by_outcome"]["user_corrected"], 1)
        events = self.store.list_task_events(task.task_id)
        feedback_events = [event for event in events if event.kind == "task.feedback"]
        self.assertEqual(len(feedback_events), 1)
        self.assertEqual(feedback_events[0].payload, {"rating": 2, "corrected": True})
        from automation.workflow_store import WorkflowConflict
        with self.assertRaises(WorkflowConflict):
            self.runtime.submit_feedback(
                actor_id="alice", task_id=task.task_id, rating=5,
            )

    def test_feedback_owner_binding_is_enforced_even_for_authorized_other_actor(self):
        task, claimed = self._enqueue_and_claim("feedback-owner-binding")
        self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        permissive_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: actor in {"alice", "bob"} and action == "task:feedback",
            learning_service=self.learning,
        )
        with self.assertRaises(KeyError):
            permissive_runtime.submit_feedback(
                actor_id="bob", task_id=task.task_id, rating=5,
            )

    def test_feedback_requires_owner_and_terminal_task(self):
        task, claimed = self._enqueue_and_claim("feedback-running")
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.submit_feedback(
                actor_id="alice", task_id=task.task_id, rating=5,
            )
        with self.assertRaises((KeyError, PermissionError)):
            self.runtime.submit_feedback(
                actor_id="bob", task_id=task.task_id, rating=5,
            )

    def test_strategy_outcomes_remain_owner_scoped(self):
        self.learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        self.learning.set_consent(
            "bob", local_learning=True, model_training=False, confirm=True,
        )
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="strategy-owner",
            name="workflow", steps=self.steps,
            learning_task_type="research", learning_strategy_id="cite_sources",
        )
        claimed = self.store.claim_next(worker_id="worker-a", owner_id="alice")
        self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            expected_lease_generation=claimed.lease_generation,
            worker_id="worker-a", result={"ok": True}, learning_owner_id="alice",
        )
        self.assertIsNone(self.learning.strategy_recommendation(
            "bob", task_type="research", min_samples=2,
        ))



if __name__ == "__main__":
    unittest.main()
