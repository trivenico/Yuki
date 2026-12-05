import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import (
    AgentPlanError, SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec,
)
from automation.mission_materializer import MissionMaterializer
from automation.mission_proposals import MissionProposalStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowConflict, WorkflowRunStore


class MissionMaterializerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        db = str(Path(self.temp.name) / "yuki.sqlite3")
        self.grants = {"mission:propose", "mission:read", "mission:approve", "mission:materialize"}
        self.proposals = MissionProposalStore(
            str(Path(self.temp.name) / "missions.sqlite"),
            authorize=lambda actor, action, resource: actor == "alice" and action in self.grants,
        )
        runtime = TaskRuntime(
            WorkflowRunStore(db),
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "task:create", "task:read", "task:cancel",
            },
        )
        self.coordinator = SpecialistAgentCoordinator(
            runtime, db,
            [SpecialistAgent(
                "researcher", "Research specialist", frozenset({"research"}),
                "emit", permissions=frozenset({"web:read"}),
            )],
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "agent:plan", "agent:read", "agent:dispatch", "agent:manage",
            },
        )
        self.materializer = MissionMaterializer(
            self.proposals, self.coordinator,
            authorize=lambda actor, action, resource: (
                actor == "alice" and action == "mission:materialize"
            ),
        )
        self.proposal = self.proposals.create(
            owner_id="alice", idempotency_key="materialize-me",
            objective="Prepare a sourced research report",
            summary="Collect sources and synthesize findings",
            subtasks=(SubtaskSpec(
                "research", "Collect approved public sources", ("research",),
                required_permissions=("web:read",), requires_approval=False,
            ),),
        )

    def _approve(self):
        return self.proposals.approve(
            owner_id="alice", proposal_id=self.proposal.proposal_id,
            expected_digest=self.proposal.proposal_digest,
        )

    def test_materializes_once_and_records_plan_without_dispatch(self):
        self._approve()
        first = self.materializer.materialize(
            actor_id="alice", proposal_id=self.proposal.proposal_id,
            expected_digest=self.proposal.proposal_digest,
        )
        second = self.materializer.materialize(
            actor_id="alice", proposal_id=self.proposal.proposal_id,
            expected_digest=self.proposal.proposal_digest,
        )
        self.assertEqual(first.plan.plan_id, second.plan.plan_id)
        self.assertFalse(first.recovered_or_replayed)
        self.assertTrue(second.recovered_or_replayed)
        self.assertEqual(second.proposal.status, "plan_materialized")
        self.assertEqual(second.proposal.plan_id, first.plan.plan_id)
        self.assertTrue(all(item.requires_approval for item in second.plan.subtasks))
        self.assertTrue(all(item.task_id is None for item in second.plan.subtasks))
        self.assertEqual(self.coordinator.list_plans(actor_id="alice", limit=10), (first.plan,))

    def test_recovery_after_plan_creation_before_materialization_record(self):
        self._approve()
        intent = self.proposals.get_approval_intent(
            owner_id="alice", proposal_id=self.proposal.proposal_id,
        )
        guarded = tuple(
            SubtaskSpec(
                item.subtask_id, item.description, item.required_capabilities,
                required_permissions=item.required_permissions,
                depends_on=item.depends_on, requires_approval=True,
            )
            for item in self.proposal.subtasks
        )
        # Simulate process death after the coordinator commit but before the
        # approval store records the plan ID.
        created = self.coordinator.submit(
            actor_id="alice", idempotency_key=intent.plan_idempotency_key,
            subtasks=guarded,
        )
        recovered = self.materializer.materialize(
            actor_id="alice", proposal_id=self.proposal.proposal_id,
            expected_digest=self.proposal.proposal_digest,
        )
        self.assertEqual(recovered.plan.plan_id, created.plan_id)
        self.assertEqual(recovered.proposal.plan_id, created.plan_id)

    def test_requires_approval_digest_owner_and_current_routing(self):
        with self.assertRaises(WorkflowConflict):
            self.materializer.materialize(
                actor_id="alice", proposal_id=self.proposal.proposal_id,
                expected_digest=self.proposal.proposal_digest,
            )
        self._approve()
        with self.assertRaises(WorkflowConflict):
            self.materializer.materialize(
                actor_id="alice", proposal_id=self.proposal.proposal_id,
                expected_digest="0" * 64,
            )
        with self.assertRaises(PermissionError):
            self.materializer.materialize(
                actor_id="mallory", proposal_id=self.proposal.proposal_id,
                expected_digest=self.proposal.proposal_digest,
            )
        self.coordinator.set_agent_enabled(
            actor_id="alice", agent_id="researcher", enabled=False,
        )
        with self.assertRaises(AgentPlanError):
            self.materializer.materialize(
                actor_id="alice", proposal_id=self.proposal.proposal_id,
                expected_digest=self.proposal.proposal_digest,
            )
        self.assertEqual(self.coordinator.list_plans(actor_id="alice", limit=10), ())


if __name__ == "__main__":
    unittest.main()
