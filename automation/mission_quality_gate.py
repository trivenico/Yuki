"""Read-only mission evidence and independent-review quality gate.

This projection never approves, accepts, or changes a mission. It combines
immutable evidence, independent assessments, and human conflict dispositions
into an explicit next-step state.
"""
from __future__ import annotations

from typing import Any

from automation.mission_conflict_resolution import MissionConflictResolutionStore
from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_review_store import MissionReviewStore


class MissionQualityGateService:
    """Produce a bounded, owner-scoped quality gate over one evidence snapshot."""

    def __init__(
        self,
        evidence: MissionEvidenceStore,
        reviews: MissionReviewStore,
        resolutions: MissionConflictResolutionStore,
        *,
        required_independent_reviews: int = 2,
    ):
        if not isinstance(evidence, MissionEvidenceStore):
            raise TypeError("evidence must be a MissionEvidenceStore")
        if not isinstance(reviews, MissionReviewStore):
            raise TypeError("reviews must be a MissionReviewStore")
        if not isinstance(resolutions, MissionConflictResolutionStore):
            raise TypeError("resolutions must be a MissionConflictResolutionStore")
        if reviews.evidence is not evidence or resolutions.reviews is not reviews:
            raise ValueError("quality gate stores must share exact evidence and review instances")
        if not (
            evidence.database_path == reviews.database_path == resolutions.database_path
        ):
            raise ValueError("quality gate stores must share the same database")
        if type(required_independent_reviews) is not int or not 1 <= required_independent_reviews <= 10:
            raise ValueError("required_independent_reviews must be between 1 and 10")
        self.evidence = evidence
        self.reviews = reviews
        self.resolutions = resolutions
        self.required_independent_reviews = required_independent_reviews

    def report(self, *, actor_id: str, snapshot_id: str) -> dict[str, Any]:
        snapshot_record = self.evidence.get(
            actor_id=actor_id, snapshot_id=snapshot_id,
        )
        snapshot = snapshot_record["snapshot"]
        review_report = self.reviews.report(
            actor_id=actor_id, snapshot_id=snapshot_id,
        )
        resolution_report = self.resolutions.report(
            actor_id=actor_id, snapshot_id=snapshot_id,
        )
        review_count = review_report["review_count"]
        review_status = review_report["status"]
        resolution_rows = resolution_report["resolutions"]
        latest_resolution = resolution_rows[-1] if resolution_rows else None

        if snapshot["status"] != "complete":
            status = "evidence_incomplete"
            next_action = "complete_or_reconcile_remaining_subtasks"
        elif review_status == "awaiting_independent_review":
            status = "awaiting_independent_review"
            next_action = "assign_independent_reviewers"
        elif review_status in {"conflicting_assessments", "additional_evidence_requested"}:
            if latest_resolution is None:
                status = "awaiting_human_conflict_resolution"
                next_action = "obtain_human_conflict_disposition"
            elif latest_resolution["decision"] == "request_more_evidence":
                status = "additional_evidence_required"
                next_action = "prepare_new_evidence_snapshot"
            elif latest_resolution["decision"] == "defer":
                status = "deferred_for_human_review"
                next_action = "resume_human_review_when_ready"
            else:
                status = "assessment_selected_pending_acceptance"
                next_action = "obtain_separate_human_mission_acceptance"
        elif review_count < self.required_independent_reviews:
            status = "awaiting_additional_independent_review"
            next_action = "assign_additional_independent_reviewer"
        else:
            status = "awaiting_human_acceptance"
            next_action = "obtain_separate_human_mission_acceptance"

        return {
            "mission_id": snapshot["mission_id"],
            "snapshot_id": snapshot_id,
            "snapshot_sha256": snapshot_record["snapshot_sha256"],
            "evidence_status": snapshot["status"],
            "finding_count": len(snapshot["findings"]),
            "incomplete_subtasks": list(snapshot["incomplete_subtasks"]),
            "failed_subtasks": list(snapshot["failed_subtasks"]),
            "independent_review_count": review_count,
            "required_independent_reviews": self.required_independent_reviews,
            "review_status": review_status,
            "reviews": review_report["reviews"],
            "human_resolutions": resolution_rows,
            "latest_human_resolution": latest_resolution,
            "quality_gate_status": status,
            "next_action": next_action,
            "dissent_preserved": resolution_report["dissent_preserved"],
            "externally_verified": False,
            "approval_granted": False,
            "mission_accepted": False,
            "automatic_actions_taken": 0,
            "human_acceptance_required": True,
        }
