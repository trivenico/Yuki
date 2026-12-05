import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import AgentPlanError, SubtaskSpec
from automation.delegation_verifier import EvidenceCriterion
from automation.mission_proposals import MissionProposalStore
from automation.workflow_store import WorkflowConflict


class MissionProposalStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "proposals.sqlite")
        self.allowed = {"alice"}
        self.store = MissionProposalStore(
            self.path,
            authorize=lambda actor, action, resource: actor in self.allowed and action in {
                "mission:propose", "mission:read",
            },
        )

    def _tasks(self):
        return (
            SubtaskSpec("research", "Collect approved public sources", ("research",),
                        required_permissions=("web:read",)),
            SubtaskSpec("report", "Prepare a sourced report", ("write",),
                        depends_on=("research",), requires_approval=True),
        )

    def test_create_is_persisted_and_never_dispatches_a_task(self):
        proposal = self.store.create(
            owner_id="alice", idempotency_key="mission-1",
            objective="Prepare a market landscape report",
            summary="Research first, then write a sourced report",
            subtasks=self._tasks(),
        )
        self.assertEqual(proposal.status, "pending_review")
        self.assertRegex(proposal.proposal_digest, r"^[a-f0-9]{64}$")
        self.assertEqual(len(proposal.subtasks), 2)
        self.assertIsNone(getattr(proposal.subtasks[0], "task_id", None))
        restarted = MissionProposalStore(
            self.path, authorize=lambda actor, action, resource: actor == "alice",
        )
        self.assertEqual(restarted.get(
            owner_id="alice", proposal_id=proposal.proposal_id
        ), proposal)

    def test_idempotency_replay_and_conflicting_intent(self):
        args = dict(
            owner_id="alice", idempotency_key="same-key",
            objective="Prepare a report", summary="Research and write",
            subtasks=self._tasks(),
        )
        first = self.store.create(**args)
        self.assertEqual(self.store.create(**args), first)
        with self.assertRaises(WorkflowConflict):
            self.store.create(**{**args, "objective": "Different objective"})

    def test_owner_isolation_applies_even_if_other_owner_has_read_grant(self):
        proposal = self.store.create(
            owner_id="alice", idempotency_key="private",
            objective="Private objective", summary="Private summary",
            subtasks=self._tasks(),
        )
        self.allowed.add("bob")
        with self.assertRaises(KeyError):
            self.store.get(owner_id="bob", proposal_id=proposal.proposal_id)
        self.assertEqual(self.store.list_for_owner(owner_id="bob"), ())

    def test_dependency_cycle_and_untrusted_evidence_contract_are_rejected(self):
        cyclic = (
            SubtaskSpec("a", "Task A", ("research",), depends_on=("b",)),
            SubtaskSpec("b", "Task B", ("write",), depends_on=("a",)),
        )
        with self.assertRaises(AgentPlanError):
            self.store.create(
                owner_id="alice", idempotency_key="cycle",
                objective="Cycle", summary="Invalid dependency graph",
                subtasks=cyclic,
            )
        with self.assertRaises(AgentPlanError):
            self.store.create(
                owner_id="alice", idempotency_key="criteria",
                objective="Evidence", summary="Model supplied evidence is not trusted",
                subtasks=(SubtaskSpec(
                    "a", "Task A", ("research",),
                    acceptance_criteria=(EvidenceCriterion("check", "untrusted-ref", "a" * 64),),
                ),),
            )

    def test_proposal_permission_is_required(self):
        with self.assertRaises(PermissionError):
            self.store.create(
                owner_id="bob", idempotency_key="denied",
                objective="No", summary="No", subtasks=self._tasks(),
            )


if __name__ == "__main__":
    unittest.main()
