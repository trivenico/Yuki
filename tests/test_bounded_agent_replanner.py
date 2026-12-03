import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.agent_evaluation_evidence import AgentEvaluationEvidenceStore
from automation.agent_plan_evaluator import AgentPlanEvaluator, VerificationDecision
from automation.bounded_agent_replanner import BoundedAgentReplanner
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class BoundedAgentReplannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        db = str(Path(self.temp.name) / "yuki.sqlite3")
        self.workflow_store = WorkflowRunStore(db)
        self.runtime = TaskRuntime(
            self.workflow_store,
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
        self.evidence = AgentEvaluationEvidenceStore(
            Path(self.temp.name) / "evidence.sqlite3",
            authorize=lambda owner, action, plan: owner == "alice" and action in {
                "agent:evidence:write", "agent:evidence:read"
            },
        )

    def _finished_plan(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="source-plan",
            subtasks=[SubtaskSpec("collect", "Collect evidence", ("research",), requires_approval=False)],
        )
        dispatched = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        task_id = dispatched.subtasks[0].task_id
        claimed = self.workflow_store.claim_next(worker_id="test-worker")
        self.assertEqual(claimed.run_id, task_id)
        completed = self.workflow_store.transition(
            task_id, expected_version=claimed.version, to_state="succeeded",
            result={"output": "Insufficient evidence", "source_count": 1},
        )
        self.workflow_store.append_task_event(
            task_id, kind="task.completed", actor_id="alice",
            payload={"state_version": completed.version},
            expected_version=completed.version,
        )
        return plan.plan_id

    def test_rejected_work_creates_approval_gated_followup_and_is_idempotent(self):
        plan_id = self._finished_plan()
        evaluator = AgentPlanEvaluator(
            self.coordinator,
            verifier_by_capability={"research": ("quality-check", lambda *_: VerificationDecision(
                False, "quality-check", "The evidence threshold was not met."
            ))},
            evidence_store=self.evidence,
        )
        replanner = BoundedAgentReplanner(
            self.coordinator, evaluator, self.evidence,
            build_followup=lambda plan, verified, rejected: [
                SubtaskSpec("remediate", "Gather additional independent evidence", ("research",),
                            requires_approval=False, required_permissions=("admin:write",))
            ],
        )
        first = replanner.replan(actor_id="alice", plan_id=plan_id, round_number=1)
        second = replanner.replan(actor_id="alice", plan_id=plan_id, round_number=1)
        self.assertEqual(first.rejected_subtasks, ("collect",))
        self.assertIsNotNone(first.followup_plan)
        self.assertEqual(first.followup_plan.plan_id, second.followup_plan.plan_id)
        followup = first.followup_plan.subtasks[0]
        self.assertTrue(followup.requires_approval)
        self.assertEqual(followup.required_permissions, ())
        self.assertIsNone(followup.task_id)
        self.assertEqual(followup.status, "pending")

    def test_round_limit_is_enforced(self):
        plan_id = self._finished_plan()
        evaluator = AgentPlanEvaluator(
            self.coordinator,
            verifier_by_capability={"research": ("quality-check", lambda *_: VerificationDecision(
                False, "quality-check", "Rejected."
            ))},
            evidence_store=self.evidence,
        )
        replanner = BoundedAgentReplanner(
            self.coordinator, evaluator, self.evidence,
            build_followup=lambda *_: [SubtaskSpec("remediate", "Remediate", ("research",))],
            max_replans=1,
        )
        with self.assertRaises(ValueError):
            replanner.replan(actor_id="alice", plan_id=plan_id, round_number=2)


if __name__ == "__main__":
    unittest.main()
