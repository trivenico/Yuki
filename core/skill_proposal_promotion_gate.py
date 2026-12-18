"""Pre-promotion verification gate for approved skill proposals.

This gate only verifies current digests and reviewer separation. It does not
register, install, import, execute, or activate any skill artifact.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from core.skill_improvement_proposals import SkillImprovementProposalStore
from core.skill_proposal_evidence import SkillProposalEvidenceVerifier, SkillProposalEvidenceError
from core.skill_artifact_store import ImmutableSkillArtifactStore, SkillArtifactStoreError


class SkillProposalPromotionError(ValueError):
    """A proposal is not eligible for a trusted promotion handoff."""


class SkillProposalPromotionGate:
    """Re-verify approved proposal material immediately before operator handoff."""

    def __init__(
        self,
        store: SkillImprovementProposalStore,
        verifier: SkillProposalEvidenceVerifier,
        artifact_store: ImmutableSkillArtifactStore | None = None,
        require_immutable_artifacts: bool = True,
    ):
        if not isinstance(require_immutable_artifacts, bool):
            raise TypeError("require_immutable_artifacts must be a bool")
        if require_immutable_artifacts and not isinstance(artifact_store, ImmutableSkillArtifactStore):
            raise ValueError("immutable_artifact_store_required")
        self.store = store
        self.verifier = verifier
        self.artifact_store = artifact_store
        self.require_immutable_artifacts = require_immutable_artifacts

    def verify(
        self, *, owner_id: str, proposal_id: str,
        current_base_manifest_sha256: str, evidence_relative_paths: list[str],
        artifact_id: str | None = None, artifact_relative_path: str | None = None,
    ) -> dict[str, Any]:
        proposal = self.store.get(owner_id=owner_id, proposal_id=proposal_id)
        if proposal is None:
            raise KeyError("proposal_not_found")
        if proposal["status"] != "approved":
            raise SkillProposalPromotionError("proposal_not_approved")
        if not proposal["reviewer_id"] or proposal["reviewer_id"] == proposal["author_id"]:
            raise SkillProposalPromotionError("independent_review_required")
        if current_base_manifest_sha256 != proposal["base_manifest_sha256"]:
            raise SkillProposalPromotionError("base_manifest_changed_since_proposal")
        if not isinstance(evidence_relative_paths, list) or len(evidence_relative_paths) != len(proposal["evidence"]):
            raise SkillProposalPromotionError("evidence_path_count_mismatch")
        try:
            if artifact_id is not None:
                if self.artifact_store is None:
                    raise SkillProposalPromotionError("immutable_artifact_store_not_configured")
                artifact_bytes = self.artifact_store.read(artifact_id)
                artifact_digest = hashlib.sha256(artifact_bytes).hexdigest()
            elif artifact_relative_path is not None and not self.require_immutable_artifacts:
                # Explicit development/test compatibility only. The default
                # production gate rejects mutable paths.
                artifact_digest = self.verifier.verify_artifact(artifact_relative_path)
            else:
                raise SkillProposalPromotionError("immutable_artifact_id_required")
            verified_evidence = [
                self.verifier.verify_evidence(kind=item["kind"], relative_path=path)
                for item, path in zip(proposal["evidence"], evidence_relative_paths)
            ]
        except (SkillProposalEvidenceError, SkillArtifactStoreError, ValueError) as exc:
            raise SkillProposalPromotionError("artifact_or_evidence_verification_failed") from exc
        if artifact_digest != proposal["proposed_artifact_sha256"]:
            raise SkillProposalPromotionError("proposed_artifact_digest_mismatch")
        if verified_evidence != proposal["evidence"]:
            raise SkillProposalPromotionError("proposal_evidence_digest_mismatch")
        # Bind the receipt to the complete reviewed context, not only the byte
        # digests. This prevents identical artifacts reviewed for different
        # owners, skills, versions, or reviewers from sharing a receipt hash.
        verification_payload = json.dumps(
            {
                "owner_id": owner_id,
                "proposal_id": proposal_id,
                "author_id": proposal["author_id"],
                "reviewer_id": proposal["reviewer_id"],
                "skill_name": proposal["skill_name"],
                "version": proposal["version"],
                "artifact_sha256": artifact_digest,
                "base_manifest_sha256": current_base_manifest_sha256,
                "evidence": [
                    {"kind": item["kind"], "sha256": item["sha256"]}
                    for item in verified_evidence
                ],
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return {
            "proposal_id": proposal_id,
            "owner_id": owner_id,
            "skill_name": proposal["skill_name"],
            "version": proposal["version"],
            "artifact_sha256": artifact_digest,
            "base_manifest_sha256": current_base_manifest_sha256,
            "evidence": verified_evidence,
            "verification_sha256": hashlib.sha256(verification_payload).hexdigest(),
            "eligible_for_operator_review": True,
            "registered": False,
            "activated": False,
            "execution_permitted": False,
        }
