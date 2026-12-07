import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.agent_plan_evaluator import AgentPlanEvaluator, VerificationDecision
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class AgentPlanEvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        db = str(Path(self.temp.name) / "yuki.sqlite3")
        self.store = WorkflowRunStore(db)
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in {
                "task:create", "task:read", "task:cancel"
            },
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, db,
            [SpecialistAgent("researcher", "Researcher", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "agent:plan", "agent:dispatch", "agent:read"
            },
        )

    def _completed_plan(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="evaluation-plan",
            subtasks=[SubtaskSpec(
                "collect", "Collect two primary sources", ("research",),
                requires_approval=False,
            )],
        )
        dispatched = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        task_id = dispatched.subtasks[0].task_id
        claimed = self.store.claim_next(worker_id="test-worker")
        self.assertEqual(claimed.run_id, task_id)
        completed = self.store.transition(
            task_id, expected_version=claimed.version, to_state="succeeded",
            result={"output": "Two primary sources", "source_count": 2},
        )
        self.store.append_task_event(
            task_id, kind="task.completed", actor_id="alice",
            payload={"state_version": completed.version},
            expected_version=completed.version,
        )
        return plan.plan_id, task_id

    def test_trusted_verifier_accepts_completed_output(self):
        plan_id, task_id = self._completed_plan()
        seen = []
        def verify(subtask, task):
            seen.append((subtask.subtask_id, task.task_id))
            task.result["source_count"] = 999
            return VerificationDecision(
                True, "source-check", "Both primary sources were verified.",
                ("source:one", "source:two"),
            )
        evaluator = AgentPlanEvaluator(
            self.coordinator,
            verifier_by_capability={"research": ("source-check", verify)},
        )
        result = evaluator.evaluate(actor_id="alice", plan_id=plan_id)
        self.assertEqual(result.verified_subtasks, ("collect",))
        self.assertEqual(result.rejected_subtasks, ())
        self.assertEqual(seen, [("collect", task_id)])
        # The verifier receives a detached result snapshot.
        authoritative = self.runtime.get(actor_id="alice", task_id=task_id)
        self.assertEqual(authoritative.result["source_count"], 2)
        self.assertEqual(len(result.evaluations[0].result_digest), 64)

    def test_missing_verifier_remains_pending_not_implicitly_accepted(self):
        plan_id, _ = self._completed_plan()
        evaluator = AgentPlanEvaluator(self.coordinator, verifier_by_capability={})
        result = evaluator.evaluate(actor_id="alice", plan_id=plan_id)
        self.assertEqual(result.pending_subtasks, ("collect",))
        self.assertEqual(result.verified_subtasks, ())

    def test_verifier_rejection_is_explicit(self):
        plan_id, _ = self._completed_plan()
        evaluator = AgentPlanEvaluator(
            self.coordinator,
            verifier_by_capability={
                "research": ("source-check", lambda subtask, task: VerificationDecision(
                    False, "source-check", "Only one source met the criteria.",
                ))
            },
        )
        result = evaluator.evaluate(actor_id="alice", plan_id=plan_id)
        self.assertEqual(result.rejected_subtasks, ("collect",))

    def test_invalid_verifier_response_fails_closed(self):
        plan_id, _ = self._completed_plan()
        evaluator = AgentPlanEvaluator(
            self.coordinator,
            verifier_by_capability={"research": ("source-check", lambda *_: True)},
        )
        with self.assertRaisesRegex(TypeError, "VerificationDecision"):
            evaluator.evaluate(actor_id="alice", plan_id=plan_id)

    def test_plan_access_and_task_access_are_enforced(self):
        plan_id, _ = self._completed_plan()
        evaluator = AgentPlanEvaluator(
            self.coordinator, verifier_by_capability={},
        )
        with self.assertRaises(PermissionError):
            evaluator.evaluate(actor_id="mallory", plan_id=plan_id)


if __name__ == "__main__":
    unittest.main()
