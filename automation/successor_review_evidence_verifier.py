"""Deterministic verifier for owner-approved successor review evidence.

This adapter resolves immutable bytes from ReviewEvidenceStore. It never trusts
a callback's boolean as proof: each manifest tuple, metadata field, byte length,
and SHA-256 digest is checked against the approved proposal and live mission.
"""
from __future__ import annotations

import hashlib
from typing import Callable

from automation.successor_review_manifest import (
    canonical_manifest_digest,
    normalize_manifest,
    proposal_manifest_binding,
)


class SuccessorReviewEvidenceVerificationError(RuntimeError):
    """Evidence or live mission scope does not match the approved review."""


class SuccessorReviewEvidenceVerifier:
    """Verify a persisted decision against the exact approved evidence bytes.

    live_scope is a trusted owner-scoped resolver and must return the current
    owner, plan, subtask, executor, source task, mission version, and task state.
    ReviewEvidenceStore must enforce approved-review membership on every read.
    """

    def __init__(self, evidence_store, *, live_scope: Callable):
        if not callable(getattr(evidence_store, "resolve_for_review", None)):
            raise TypeError("evidence_store must provide resolve_for_review()")
        if not callable(live_scope):
            raise TypeError("live_scope callback is required")
        self.evidence_store = evidence_store
        self._live_scope = live_scope

    def __call__(self, owner_id: str, proposal, decision) -> bool:
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise SuccessorReviewEvidenceVerificationError("owner identity is invalid")
        owner = owner_id.strip()
        if (
            getattr(proposal, "owner_id", None) != owner
            or getattr(decision, "owner_id", None) != owner
            or getattr(proposal, "successor_review_id", None) != getattr(decision, "review_id", None)
            or getattr(proposal, "mission_id", None) != getattr(decision, "mission_id", None)
            or getattr(proposal, "manifest_digest", None) != getattr(decision, "manifest_digest", None)
        ):
            raise SuccessorReviewEvidenceVerificationError("proposal and decision binding mismatch")

        try:
            scope = self._live_scope(owner, proposal)
        except Exception as exc:
            raise SuccessorReviewEvidenceVerificationError("live mission scope is unavailable") from exc
        if not isinstance(scope, dict) or (
            scope.get("owner_id") != owner
            or scope.get("mission_id") != proposal.mission_id
            or scope.get("plan_id") != proposal.plan_id
            or scope.get("subtask_id") != proposal.subtask_id
            or scope.get("executor_agent_id") != proposal.executor_agent_id
            or scope.get("source_task_id") != proposal.source_task_id
            or type(scope.get("mission_version")) is not int
            or scope.get("mission_version") != proposal.mission_version
            or scope.get("source_task_state") != "succeeded"
        ):
            raise SuccessorReviewEvidenceVerificationError("live mission or source task changed")

        try:
            manifest = normalize_manifest(proposal.evidence_manifest)
            binding = proposal_manifest_binding(
                owner_id=proposal.owner_id,
                plan_id=proposal.plan_id,
                subtask_id=proposal.subtask_id,
                executor_agent_id=proposal.executor_agent_id,
                reviewer_agent_id=proposal.reviewer_agent_id,
                evidence_refs=proposal.evidence_refs,
                supersedes_review_id=proposal.supersedes_review_id,
                supersedes_decision_digest=proposal.supersedes_decision_digest,
                source_task_id=proposal.source_task_id,
                mission_version=proposal.mission_version,
                mission_id=proposal.mission_id,
            )
            digest = canonical_manifest_digest(binding=binding, manifest=manifest)
        except Exception as exc:
            raise SuccessorReviewEvidenceVerificationError("approved evidence manifest is invalid") from exc
        if digest != proposal.manifest_digest:
            raise SuccessorReviewEvidenceVerificationError("approved evidence manifest digest changed")

        live_manifest = scope.get("evidence_manifest")
        if live_manifest is not None:
            try:
                if normalize_manifest(live_manifest) != manifest:
                    raise SuccessorReviewEvidenceVerificationError("live acceptance criteria changed")
            except SuccessorReviewEvidenceVerificationError:
                raise
            except Exception as exc:
                raise SuccessorReviewEvidenceVerificationError("live acceptance criteria are invalid") from exc

        assessments = getattr(decision, "assessments", None)
        if not isinstance(assessments, tuple) or len(assessments) != len(manifest):
            raise SuccessorReviewEvidenceVerificationError("decision does not assess every approved criterion")
        by_id = {item.criterion_id: item for item in assessments}
        if len(by_id) != len(assessments) or set(by_id) != {item[0] for item in manifest}:
            raise SuccessorReviewEvidenceVerificationError("decision criterion IDs differ from approved manifest")

        for criterion_id, evidence_ref, expected_sha256, acceptance in manifest:
            assessment = by_id[criterion_id]
            if (
                assessment.evidence_refs != (evidence_ref,)
                or assessment.acceptance_statement != acceptance
            ):
                raise SuccessorReviewEvidenceVerificationError("decision evidence or acceptance statement changed")
            try:
                resolved = self.evidence_store.resolve_for_review(
                    actor_id=owner,
                    review_id=proposal.successor_review_id,
                    evidence_ref=evidence_ref,
                    expected_sha256=expected_sha256,
                )
            except Exception as exc:
                raise SuccessorReviewEvidenceVerificationError("approved evidence bytes are unavailable") from exc
            metadata = getattr(resolved, "metadata", None)
            content = getattr(resolved, "content", None)
            if (
                metadata is None
                or getattr(metadata, "evidence_ref", None) != evidence_ref
                or not isinstance(getattr(metadata, "source_task_id", None), str)\n                or not getattr(metadata, "source_task_id", "").strip()
                or getattr(metadata, "sha256", None) != expected_sha256
                or not isinstance(content, bytes)
                or not content
                or getattr(metadata, "size_bytes", None) != len(content)
                or hashlib.sha256(content).hexdigest() != expected_sha256
            ):
                raise SuccessorReviewEvidenceVerificationError("evidence metadata or byte digest mismatch")
        return True
