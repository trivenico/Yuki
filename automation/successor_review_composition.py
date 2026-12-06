"""Explicit dependency-injection root for successor-review lifecycle stores.

This module intentionally requires every authority-bearing callback. It has no
permissive defaults, environment-derived identities, or model-controlled policy.
The application must pass adapters backed by authenticated owner, mission,
reviewer, task and evidence records.
"""
from __future__ import annotations

from automation.independent_review_successors import ReviewSuccessorProposalStore
from automation.review_evidence_store import ReviewEvidenceStore
from automation.successor_review_decisions import SuccessorReviewDecisionStore
from automation.successor_review_evidence_verifier import SuccessorReviewEvidenceVerifier
from automation.successor_review_materializer import SuccessorReviewMaterializer
from automation.successor_review_pipeline import SuccessorReviewPipeline
from automation.task_runtime import TaskRuntime


class SuccessorReviewComposition:
    """Compose concrete lifecycle stores from mandatory trusted adapters."""

    def __init__(
        self, *, runtime: TaskRuntime,
        proposal_database_path: str, materializer_database_path: str,
        decision_database_path: str, evidence_database_path: str,
        proposal_authorize, predecessor_scope, reviewer_eligible,
        proposal_manifest_resolver, proposal_audit,
        materializer_authorize, materializer_live_scope, reviewer_info,
        materializer_manifest_resolver, evidence_available,
        decision_authorize, decision_review_scope, reviewer_task_state,
        decision_audit,
        evidence_authorize, evidence_task_state, review_allows_evidence,
        evidence_audit, verification_live_scope, reconcile_verified,
    ) -> None:
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime")
        callbacks = {
            "proposal_authorize": proposal_authorize,
            "predecessor_scope": predecessor_scope,
            "reviewer_eligible": reviewer_eligible,
            "proposal_manifest_resolver": proposal_manifest_resolver,
            "proposal_audit": proposal_audit,
            "materializer_authorize": materializer_authorize,
            "materializer_live_scope": materializer_live_scope,
            "reviewer_info": reviewer_info,
            "materializer_manifest_resolver": materializer_manifest_resolver,
            "evidence_available": evidence_available,
            "decision_authorize": decision_authorize,
            "decision_review_scope": decision_review_scope,
            "reviewer_task_state": reviewer_task_state,
            "decision_audit": decision_audit,
            "evidence_authorize": evidence_authorize,
            "evidence_task_state": evidence_task_state,
            "review_allows_evidence": review_allows_evidence,
            "evidence_audit": evidence_audit,
            "verification_live_scope": verification_live_scope,
            "reconcile_verified": reconcile_verified,
        }
        missing = [name for name, callback in callbacks.items() if not callable(callback)]
        if missing:
            raise TypeError("trusted composition callbacks are required: " + ", ".join(missing))

        self.proposals = ReviewSuccessorProposalStore(
            proposal_database_path, authorize=proposal_authorize,
            predecessor_scope=predecessor_scope, reviewer_eligible=reviewer_eligible,
            manifest_resolver=proposal_manifest_resolver, audit=proposal_audit,
        )
        self.evidence = ReviewEvidenceStore(
            evidence_database_path, authorize=evidence_authorize,
            task_state=evidence_task_state,
            review_allows_evidence=review_allows_evidence, audit=evidence_audit,
        )
        self.materializer = SuccessorReviewMaterializer(
            self.proposals, runtime, database_path=materializer_database_path,
            authorize=materializer_authorize, live_scope=materializer_live_scope,
            reviewer_info=reviewer_info,
            manifest_resolver=materializer_manifest_resolver,
            evidence_available=evidence_available,
        )
        self.decisions = SuccessorReviewDecisionStore(
            decision_database_path, authorize=decision_authorize,
            review_scope=decision_review_scope, task_state=reviewer_task_state,
            audit=decision_audit,
        )
        self.evidence_verifier = SuccessorReviewEvidenceVerifier(
            self.evidence, live_scope=verification_live_scope,
        )
        self.pipeline = SuccessorReviewPipeline(
            self.proposals, self.materializer, self.decisions,
            self.evidence_verifier, reconcile_verified=reconcile_verified,
        )
