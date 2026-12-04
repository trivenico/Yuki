"""Tests for proposal-to-specialist orchestration boundary."""
import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from learning.improvement_proposals import ImprovementProposalStore
from learning.proposal_review import ProposalReviewEngine
from learning.proposal_orchestrator import ProposalAgentOrchestrator, proposal_review_specialists, ProposalOrchestrationError


    def test_review_roles_are_least_privilege(self):
        agents = proposal_review_specialists()
        self.assertEqual({item.agent_id for item in agents}, {
            "agent_security", "agent_architecture", "agent_testing", "agent_evaluation",
        })
        self.assertTrue(all(item.action == "emit" and not item.permissions for item in agents))
        self.assertEqual({next(iter(item.capabilities)) for item in agents}, {
            "proposal_review_security", "proposal_review_architecture",
            "proposal_review_testing", "proposal_review_evaluation",
        })

class ProposalAgentOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.proposals = ImprovementProposalStore(root / "proposals.json")
        self.proposal = self.proposals.generate({
            "contains_conversation_content": False,
            "by_task_type": {"coding": {"success": 2, "failure": 4, "partial": 0, "user_corrected": 0}},
        })[0]
        self.reviews = ProposalReviewEngine(
            root / "reviews.json", self.proposals, authorize=lambda actor, role, packet: actor == role,
        )
        db = str(root / "tasks.sqlite3")
        runtime = TaskRuntime(WorkflowRunStore(db), authorize=lambda actor, action, task: False)
        roles = ("security", "architecture", "testing", "evaluation")
        agents = [SpecialistAgent(
            "agent_" + role, role.title() + " reviewer",
            frozenset({"proposal_review_" + role}), "emit",
        ) for role in roles]
        self.coordinator = SpecialistAgentCoordinator(
            runtime, db, agents, authorize=lambda actor, action, resource: actor == "owner" and action == "agent:plan",
        )
        self.orchestrator = ProposalAgentOrchestrator(self.reviews, self.proposals, self.coordinator)

    def test_creates_four_isolated_approval_gated_review_tasks(self):
        result = self.orchestrator.create_review_plan(
            actor_id="owner", proposal_id=self.proposal.proposal_id,
        )
        self.assertEqual(result.packet.status, "pending")
        self.assertEqual(len(result.plan.subtasks), 4)
        by_id = {item.subtask_id: item for item in result.plan.subtasks}
        self.assertEqual(set(by_id), {
            "review_security", "review_architecture", "review_testing", "review_evaluation",
        })
        for item in by_id.values():
            self.assertTrue(item.requires_approval)
            self.assertEqual(item.required_permissions, ())
            self.assertIsNone(item.task_id)
            self.assertEqual(item.status, "pending")
        self.assertEqual(len({item.agent_id for item in by_id.values()}), 4)

    def test_plan_is_idempotent_for_same_packet(self):
        first = self.orchestrator.create_review_plan(actor_id="owner", proposal_id=self.proposal.proposal_id)
        second = self.orchestrator.create_review_plan(actor_id="owner", proposal_id=self.proposal.proposal_id)
        self.assertEqual(first.plan.plan_id, second.plan.plan_id)

    def test_unknown_proposal_fails_closed(self):
        with self.assertRaises(ProposalOrchestrationError):
            self.orchestrator.create_review_plan(actor_id="owner", proposal_id="insight-00000000000000000000")

    def test_missing_role_capability_prevents_partial_plan(self):
        root = Path(self.temp.name)
        db = str(root / "tasks-missing.sqlite3")
        runtime = TaskRuntime(WorkflowRunStore(db), authorize=lambda actor, action, task: False)
        agents = [SpecialistAgent("security", "Security reviewer",
                                  frozenset({"proposal_review_security"}), "emit")]
        coordinator = SpecialistAgentCoordinator(
            runtime, db, agents, authorize=lambda actor, action, resource: actor == "owner" and action == "agent:plan",
        )
        orchestrator = ProposalAgentOrchestrator(self.reviews, self.proposals, coordinator)
        with self.assertRaises(ProposalOrchestrationError):
            orchestrator.create_review_plan(actor_id="owner", proposal_id=self.proposal.proposal_id)

    def test_unauthorized_plan_creation_does_not_dispatch_tasks(self):
        with self.assertRaises(ProposalOrchestrationError):
            self.orchestrator.create_review_plan(actor_id="intruder", proposal_id=self.proposal.proposal_id)

if __name__ == "__main__":
    unittest.main()