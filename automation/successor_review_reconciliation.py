"""Owner-authorized reconciliation of verified successor review decisions."""
from __future__ import annotations

import re
from typing import Callable

from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.independent_review_successors import (
    ReviewSuccessorProposalStore,
)
from automation.successor_review_decisions import SuccessorReviewDecisionStore

_ID = re.compile(r"^[a-f0-9]{32}$")


class SuccessorReviewReconciliationConflict(RuntimeError):
    """The successor decision or deterministic evidence is not reconcilable."""


class SuccessorReviewReconciler:
    """Record successor decisions and advance the active review pointer only when verified.

    evidence_verifier is a trusted server-side callback. It must independently
    resolve the approved successor evidence through the owner-scoped evidence
    store, verify every stored digest, ensure the manifest still matches the
    approved mission version, and return True only when all checks pass.
    """

    def __init__(
        self,
        coordinator: SpecialistAgentCoordinator,
        proposal_store: ReviewSuccessorProposalStore,
        decision_store: SuccessorReviewDecisionStore,
        *,
        evidence_verifier: Callable[[str, object, object], bool],
    ) -> None:
        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator")
        if not isinstance(proposal_store, ReviewSuccessorProposalStore):
            raise TypeError("proposal_store must be a ReviewSuccessorProposalStore")
        if not isinstance(decision_store, SuccessorReviewDecisionStore):
            raise TypeError("decision_store must be a SuccessorReviewDecisionStore")
        if not callable(evidence_verifier):
            raise TypeError("a trusted deterministic evidence verifier is required")
        self.coordinator = coordinator
        self.proposal_store = proposal_store
        self.decision_store = decision_store
        self._evidence_verifier = evidence_verifier

    def reconcile(
        self, *, actor_id: str, successor_review_id: str, confirm: bool,
    ) -> dict[str, object]:
        if confirm is not True:
            raise ValueError("explicit owner confirmation is required")
        if (
            not isinstance(actor_id, str) or not actor_id.strip()
            or len(actor_id) > 200 or chr(0) in actor_id
        ):
            raise ValueError("actor_id must be bounded non-empty text")
        if not isinstance(successor_review_id, str) or not _ID.fullmatch(successor_review_id):
            raise ValueError("successor_review_id must be 32 lowercase hexadecimal characters")
        owner = actor_id.strip()
        proposal = self.proposal_store.get(
            owner_id=owner, successor_review_id=successor_review_id,
        )
        decision = self.decision_store.get(
            owner_id=owner, review_id=successor_review_id,
        )
        # Fail closed before consulting the evidence adapter if either durable
        # record is not the exact owner-approved proposal/decision pair.
        if (
            proposal.owner_id != owner
            or proposal.successor_review_id != successor_review_id
            or proposal.status != "approved_pending_task"
            or decision.owner_id != owner
            or decision.review_id != successor_review_id
            or decision.manifest_digest != proposal.manifest_digest
            or decision.plan_id != proposal.plan_id
            or decision.subtask_id != proposal.subtask_id
            or decision.executor_agent_id != proposal.executor_agent_id
            or decision.reviewer_agent_id != proposal.reviewer_agent_id
            or decision.supersedes_review_id != proposal.supersedes_review_id
            or decision.supersedes_decision_digest != proposal.supersedes_decision_digest
            or decision.outcome not in {"verified", "failed", "inconclusive", "evidence_insufficient"}
        ):
            raise SuccessorReviewReconciliationConflict(
                "successor decision does not match the owner-approved proposal"
            )
        try:
            verified = self._evidence_verifier(owner, proposal, decision) is True
        except Exception as exc:
            raise SuccessorReviewReconciliationConflict(
                "successor deterministic evidence verification is unavailable"
            ) from exc
        if not verified:
            raise SuccessorReviewReconciliationConflict(
                "successor deterministic evidence verification did not pass"
            )
        recorded = self.coordinator.record_successor_independent_review(
            actor_id=owner, proposal=proposal, decision=decision,
        )
        advanced = recorded["active_pointer_advanced"] is True
        return {
            "successor_review_id": successor_review_id,
            "plan_id": proposal.plan_id,
            "subtask_id": proposal.subtask_id,
            "active_review_id": recorded["active_review_id"],
            "outcome": recorded["outcome"],
            "decision_digest": decision.decision_digest,
            "decision_recorded": True,
            "reconciled": advanced,
            "active_pointer_advanced": advanced,
            "dispatched": False,
            "task_approved": False,
        }
