"""Explicit orchestration boundary for the independent successor-review lifecycle.

This class coordinates already-configured stores. Every authorization, mission,
reviewer, evidence-manifest and reconciliation callback remains operator-owned;
the pipeline never infers authority from model output.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True, slots=True)
class MissionReconciliationReceipt:
    """Receipt returned only after the authoritative mission store commits a CAS."""
    mission_id: str
    expected_version: int
    new_version: int
    idempotency_key: str
    applied: bool


class SuccessorReviewPipelineError(RuntimeError):
    """A successor-review lifecycle stage could not be safely completed."""


class SuccessorReviewPipeline:
    def __init__(
        self, proposal_store, materializer, decision_store, evidence_verifier,
        *, reconcile_verified: Callable,
    ) -> None:
        required = (
            (proposal_store, "create"), (proposal_store, "approve"),
            (proposal_store, "get"), (materializer, "materialize"),
            (materializer, "get_task_id_for_review"),
            (decision_store, "record"), (decision_store, "get"),
        )
        if any(not callable(getattr(obj, method, None)) for obj, method in required):
            raise TypeError("proposal, materializer and decision stores do not satisfy the lifecycle contract")
        if not callable(evidence_verifier) or not callable(reconcile_verified):
            raise TypeError("evidence_verifier and reconcile_verified callbacks are required")
        self.proposals = proposal_store
        self.materializer = materializer
        self.decisions = decision_store
        self.verify_evidence = evidence_verifier
        self.reconcile_verified = reconcile_verified

    def propose(self, **owner_confirmed_request):
        return self.proposals.create(**owner_confirmed_request)

    def approve(self, **owner_confirmed_approval):
        return self.proposals.approve(**owner_confirmed_approval)

    def materialize(self, *, owner_id: str, successor_review_id: str):
        return self.materializer.materialize(
            owner_id=owner_id, successor_review_id=successor_review_id,
        )

    def record_decision(self, *, reviewer_agent_id: str, review_id: str, assessments):
        return self.decisions.record(
            reviewer_agent_id=reviewer_agent_id, review_id=review_id,
            assessments=assessments,
        )

    def verify_and_reconcile(self, *, owner_id: str, review_id: str):
        proposal = self.proposals.get(
            owner_id=owner_id, successor_review_id=review_id,
        )
        decision = self.decisions.get(owner_id=owner_id, review_id=review_id)
        if (
            getattr(proposal, "owner_id", None) != owner_id
            or getattr(proposal, "successor_review_id", None) != review_id
            or getattr(proposal, "status", None) != "approved_pending_task"
        ):
            raise SuccessorReviewPipelineError("proposal is not bound to this owner and approved review")
        try:
            materialized_task_id = self.materializer.get_task_id_for_review(
                owner_id=owner_id, successor_review_id=review_id,
                manifest_digest=proposal.manifest_digest,
            )
        except Exception as exc:
            raise SuccessorReviewPipelineError("approved reviewer-task binding is unavailable") from exc
        expected_decision_binding = {
            "owner_id": owner_id,
            "review_id": review_id,
            "reviewer_agent_id": proposal.reviewer_agent_id,
            "reviewer_task_id": materialized_task_id,
            "plan_id": proposal.plan_id,
            "subtask_id": proposal.subtask_id,
            "executor_agent_id": proposal.executor_agent_id,
            "supersedes_review_id": proposal.supersedes_review_id,
            "supersedes_decision_digest": proposal.supersedes_decision_digest,
            "manifest_digest": proposal.manifest_digest,
        }
        if any(
            getattr(decision, field, None) != expected
            for field, expected in expected_decision_binding.items()
        ):
            raise SuccessorReviewPipelineError("immutable decision does not match the approved reviewer-task binding")
        try:
            verified = self.verify_evidence(owner_id, proposal, decision)
        except Exception as exc:
            raise SuccessorReviewPipelineError("independent evidence verification failed") from exc
        if verified is not True:
            raise SuccessorReviewPipelineError("evidence verifier did not return an explicit success")
        # Evidence integrity and reviewer outcome are separate facts. A
        # byte-valid failed/inconclusive review must never mark work verified.
        if decision.outcome != "verified":
            return {"status": decision.outcome, "reconciled": False, "decision_digest": decision.decision_digest}
        expected_version = getattr(proposal, "mission_version", None)
        mission_id = getattr(proposal, "mission_id", None)
        if (not isinstance(mission_id, str) or not mission_id.strip()
                or type(expected_version) is not int or expected_version < 1):
            raise SuccessorReviewPipelineError("proposal lacks authoritative mission identity and version")
        idempotency_key = "successor-review:" + decision.decision_digest
        try:
            receipt = self.reconcile_verified(
                owner_id=owner_id, proposal=proposal, decision=decision,
                mission_id=mission_id, expected_version=expected_version,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            raise SuccessorReviewPipelineError("verified decision could not be reconciled") from exc
        if (not isinstance(receipt, MissionReconciliationReceipt)
                or receipt.mission_id != mission_id
                or receipt.expected_version != expected_version
                or receipt.new_version != expected_version + 1
                or receipt.idempotency_key != idempotency_key
                or receipt.applied is not True):
            raise SuccessorReviewPipelineError("authoritative mission CAS did not return a valid commit receipt")
        return {"status": "verified", "reconciled": True,
                "decision_digest": decision.decision_digest, "reconciliation": receipt}
