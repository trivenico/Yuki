"""Explicit dependency-injection root for successor-review lifecycle stores.

This module intentionally requires every authority-bearing callback. It has no
permissive defaults, environment-derived identities, or model-controlled policy.
The application must pass adapters backed by authenticated owner, mission,
reviewer, task and evidence records.
"""
from __future__ import annotations

from pathlib import Path

from automation.independent_review_successors import ReviewSuccessorProposalStore
from automation.mission_store import MissionStore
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
        evidence_audit, verification_live_scope, mission_authorize,
    ) -> None:
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime")
        if not callable(runtime.authorize):
            raise TypeError("runtime must have an explicit task authorization adapter")
        database_paths = {
            "workflow": runtime.store.database_path,
            "proposals": proposal_database_path,
            "materializer": materializer_database_path,
            "decisions": decision_database_path,
            "evidence": evidence_database_path,
        }
        normalized_paths = {}
        for name, value in database_paths.items():
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} database path must be non-empty text")
            normalized_paths[name] = str(Path(value).expanduser().resolve(strict=False))
        if len(set(normalized_paths.values())) != len(normalized_paths):
            raise ValueError("workflow, proposal, materializer, decision and evidence databases must use distinct paths")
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
            "mission_authorize": mission_authorize,
        }
        missing = [name for name, callback in callbacks.items() if not callable(callback)]
        if missing:
            raise TypeError("trusted composition callbacks are required: " + ", ".join(missing))

        self.missions = MissionStore(runtime.store, authorize=mission_authorize)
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
            self.evidence_verifier, reconcile_verified=self._reconcile_verified,
        )

    def _reconcile_verified(self, *, owner_id: str, proposal, decision):
        """Commit a verified successor directly through the canonical mission CAS."""
        if (
            getattr(proposal, "owner_id", None) != owner_id
            or getattr(decision, "owner_id", None) != owner_id
            or getattr(proposal, "mission_id", None) != getattr(decision, "mission_id", None)
            or getattr(proposal, "plan_id", None) != getattr(decision, "plan_id", None)
            or getattr(proposal, "subtask_id", None) != getattr(decision, "subtask_id", None)
            or getattr(proposal, "supersedes_decision_digest", None) != getattr(decision, "supersedes_decision_digest", None)
            or getattr(decision, "outcome", None) != "verified"
        ):
            raise PermissionError("verified decision is not bound to the approved mission scope")
        mission = self.missions.get(mission_id=proposal.mission_id, owner_id=owner_id)
        if (
            mission.plan_id != proposal.plan_id
            or mission.version != proposal.mission_version
            or mission.active_decision_digest != proposal.supersedes_decision_digest
        ):
            raise RuntimeError("canonical mission version or predecessor decision changed")
        return self.missions.reconcile_successor(
            owner_id=owner_id, mission_id=proposal.mission_id,
            plan_id=proposal.plan_id, subtask_id=proposal.subtask_id,
            expected_version=proposal.mission_version,
            predecessor_decision_digest=proposal.supersedes_decision_digest,
            successor_decision_digest=decision.decision_digest,
            idempotency_key=f"successor:{proposal.successor_review_id}:{decision.decision_digest}",
            outcome="verified",
        )
