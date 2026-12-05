"""Crash-recoverable materialization of explicitly approved JARVIS missions.

This boundary creates a durable specialist plan only. It never advances the
plan, creates workflow tasks, approves task actions, or dispatches workers.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable

from automation.agent_coordinator import AgentPlan, SpecialistAgentCoordinator
from automation.mission_proposals import MissionProposal, MissionProposalStore
from automation.workflow_store import WorkflowConflict


@dataclass(frozen=True)
class MissionMaterializationResult:
    proposal: MissionProposal
    plan: AgentPlan
    recovered_or_replayed: bool


class MissionMaterializer:
    """Revalidate and idempotently materialize a durable approval intent."""

    def __init__(
        self,
        proposals: MissionProposalStore,
        coordinator: SpecialistAgentCoordinator,
        *,
        authorize: Callable[[str, str, str], bool],
    ) -> None:
        if not isinstance(proposals, MissionProposalStore):
            raise TypeError("proposals must be a MissionProposalStore")
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not callable(authorize):
            raise TypeError("trusted authorization callback required")
        self.proposals = proposals
        self.coordinator = coordinator
        self.authorize = authorize

    def materialize(
        self, *, actor_id: str, proposal_id: str, expected_digest: str,
    ) -> MissionMaterializationResult:
        if (
            not isinstance(actor_id, str) or not actor_id.strip()
            or len(actor_id) > 200 or "\\x00" in actor_id
        ):
            raise ValueError("actor_id must be bounded non-empty text")
        if (
            not isinstance(proposal_id, str) or not proposal_id.strip()
            or len(proposal_id) > 64 or "\\x00" in proposal_id
        ):
            raise ValueError("proposal_id must be bounded non-empty text")
        if (
            not isinstance(expected_digest, str) or len(expected_digest) != 64
            or any(ch not in "0123456789abcdef" for ch in expected_digest)
        ):
            raise ValueError("expected_digest must be a SHA-256 hex digest")
        owner = actor_id.strip()
        if not self.authorize(owner, "mission:materialize", proposal_id):
            raise PermissionError("mission materialization is not authorized")

        # Both reads are owner-scoped. Approval intent is the durable source of
        # the idempotency key; caller input can never choose or replace it.
        proposal = self.proposals.get(owner_id=owner, proposal_id=proposal_id)
        intent = self.proposals.get_approval_intent(
            owner_id=owner, proposal_id=proposal_id,
        )
        if proposal.proposal_digest != expected_digest or intent.proposal_digest != expected_digest:
            raise WorkflowConflict("proposal digest differs from approved revision")
        if proposal.status not in {"approved_pending_plan", "plan_materialized"}:
            raise WorkflowConflict("mission proposal has not been approved")

        # Revalidate current specialist routing on every attempt, including
        # retries after a crash. Keep the independent action-approval boundary.
        guarded_subtasks = tuple(
            replace(item, requires_approval=True) for item in proposal.subtasks
        )
        self.coordinator.preview_assignments(
            actor_id=owner, subtasks=guarded_subtasks,
        )
        plan = self.coordinator.submit(
            actor_id=owner,
            idempotency_key=intent.plan_idempotency_key,
            subtasks=guarded_subtasks,
        )
        recorded = self.proposals.record_plan_materialized(
            owner_id=owner, proposal_id=proposal_id,
            proposal_digest=expected_digest, plan_id=plan.plan_id,
        )
        return MissionMaterializationResult(
            proposal=recorded, plan=plan,
            recovered_or_replayed=(proposal.status == "plan_materialized"),
        )
