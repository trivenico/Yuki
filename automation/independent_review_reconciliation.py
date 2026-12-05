"""Owner-scoped bridge from immutable reviewer decisions into mission state.

The adapter loads both records from their authoritative stores; callers never
supply a reviewer outcome or a manifest digest to be trusted.
"""
from __future__ import annotations

from automation.agent_coordinator import AgentPlanError, SpecialistAgentCoordinator
from automation.independent_review_decisions import (
    IndependentReviewDecisionDenied,
    IndependentReviewDecisionStore,
)
from automation.independent_review_store import IndependentReviewProposalStore


class IndependentReviewReconciler:
    """Apply one persisted, reviewer-authenticated decision to its mission."""

    def __init__(
        self,
        coordinator: SpecialistAgentCoordinator,
        proposal_store: IndependentReviewProposalStore,
        decision_store: IndependentReviewDecisionStore,
    ) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not isinstance(proposal_store, IndependentReviewProposalStore):
            raise TypeError("proposal_store must be an IndependentReviewProposalStore")
        if not isinstance(decision_store, IndependentReviewDecisionStore):
            raise TypeError("decision_store must be an IndependentReviewDecisionStore")
        self.coordinator = coordinator
        self.proposal_store = proposal_store
        self.decision_store = decision_store

    def reconcile(self, *, actor_id: str, review_id: str) -> dict[str, object]:
        """Load the approved proposal and immutable decision, then reconcile once."""
        proposal = self.proposal_store.get(owner_id=actor_id, review_id=review_id)
        try:
            decision = self.decision_store.get(owner_id=actor_id, review_id=review_id)
        except KeyError as exc:
            raise IndependentReviewDecisionDenied("a persisted reviewer decision is required") from exc
        outcome = self.coordinator.record_independent_review(
            actor_id=actor_id, proposal=proposal, decision=decision,
        )
        plan = self.coordinator.get_plan(actor_id=actor_id, plan_id=proposal.plan_id)
        subtask = next((item for item in plan.subtasks if item.subtask_id == proposal.subtask_id), None)
        if subtask is None:
            raise AgentPlanError("reviewed mission subtask disappeared during reconciliation")
        return {
            "plan_id": proposal.plan_id,
            "subtask_id": proposal.subtask_id,
            "review_id": proposal.review_id,
            "decision_digest": decision.decision_digest,
            "semantic_review_status": outcome,
            "verification_status": subtask.verification_status,
            "mission_verified": (
                subtask.verification_status == "verified" and outcome == "verified"
            ),
            "read_only": False,
            "dispatched": False,
        }
