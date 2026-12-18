"""Tests for digest-bound skill proposal promotion preflight."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from core.skill_improvement_proposals import SkillImprovementProposalStore
from core.skill_artifact_store import ImmutableSkillArtifactStore
from core.skill_proposal_evidence import SkillProposalEvidenceVerifier
from core.skill_proposal_promotion_gate import (
    SkillProposalPromotionError,
    SkillProposalPromotionGate,
)


class SkillProposalPromotionGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "artifacts").mkdir()
        (self.root / "evidence").mkdir()
        self.artifact = b"# approved candidate bytes\n"
        self.report = b"isolated test report digest\n"
        (self.root / "artifacts" / "candidate.py").write_bytes(self.artifact)
        (self.root / "evidence" / "tests.txt").write_bytes(self.report)
        self.store = SkillImprovementProposalStore(self.root / "ledger.sqlite3")
        self.verifier = SkillProposalEvidenceVerifier(self.root)
        self.base = "1" * 64
        self.artifact_digest = hashlib.sha256(self.artifact).hexdigest()
        self.evidence_digest = hashlib.sha256(self.report).hexdigest()
        self.proposal = self.store.submit(
            owner_id="owner-a", author_id="author-a",
            skill_name="research_helper", base_manifest_sha256=self.base,
            proposed_artifact_sha256=self.artifact_digest, version=1,
            rationale="reliability",
            evidence=[{"kind": "test", "sha256": self.evidence_digest}],
        )
        self.artifact_store = ImmutableSkillArtifactStore(self.root / "immutable-artifacts")
        self.staged = self.artifact_store.stage(self.artifact)
        self.gate = SkillProposalPromotionGate(
            self.store, self.verifier, artifact_store=self.artifact_store,
        )

    def approve(self):
        return self.store.review(
            owner_id="owner-a", proposal_id=self.proposal["proposal_id"],
            reviewer_id="reviewer-b", decision="approved",
            review_evidence_sha256="2" * 64,
        )

    def verify(self, **kwargs):
        values = {
            "owner_id": "owner-a",
            "proposal_id": self.proposal["proposal_id"],
            "current_base_manifest_sha256": self.base,
            "artifact_relative_path": None,
            "artifact_id": self.staged["artifact_id"],
            "evidence_relative_paths": ["evidence/tests.txt"],
        }
        values.update(kwargs)
        return self.gate.verify(**values)

    def test_approved_exact_artifact_and_evidence_are_eligible_not_activated(self):
        self.approve()
        result = self.verify()
        self.assertTrue(result["eligible_for_operator_review"])
        self.assertFalse(result["registered"])
        self.assertFalse(result["activated"])
        self.assertFalse(result["execution_permitted"])
        self.assertEqual(result["artifact_sha256"], self.artifact_digest)
        self.assertEqual(result["evidence"][0]["sha256"], self.evidence_digest)
        self.assertEqual(len(result["verification_sha256"]), 64)
        expected_receipt = {
            "owner_id": "owner-a",
            "proposal_id": self.proposal["proposal_id"],
            "author_id": "author-a",
            "reviewer_id": "reviewer-b",
            "skill_name": "research_helper",
            "version": 1,
            "artifact_sha256": self.artifact_digest,
            "base_manifest_sha256": self.base,
            "evidence": [{"kind": "test", "sha256": self.evidence_digest}],
        }
        import json
        expected_digest = hashlib.sha256(
            json.dumps(
                expected_receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode("utf-8")
        ).hexdigest()
        self.assertEqual(result["verification_sha256"], expected_digest)

    def test_immutable_artifact_id_passes_without_mutable_path(self):
        self.approve()
        result = self.verify(artifact_relative_path=None, artifact_id=self.staged["artifact_id"])
        self.assertEqual(result["artifact_sha256"], self.artifact_digest)
        self.assertFalse(result["execution_permitted"])

    def test_unknown_or_tampered_immutable_artifact_blocks_handoff(self):
        self.approve()
        with self.assertRaisesRegex(SkillProposalPromotionError, "artifact_or_evidence"):
            self.verify(artifact_relative_path=None, artifact_id="0" * 64)

    def test_mutable_path_is_rejected_by_default(self):
        self.approve()
        with self.assertRaisesRegex(SkillProposalPromotionError, "artifact_or_evidence"):
            self.verify(artifact_id=None, artifact_relative_path="artifacts/candidate.py")

    def test_pending_or_rejected_proposal_cannot_pass_gate(self):
        with self.assertRaisesRegex(SkillProposalPromotionError, "not_approved"):
            self.verify()
        self.store.review(
            owner_id="owner-a", proposal_id=self.proposal["proposal_id"],
            reviewer_id="reviewer-b", decision="rejected",
            review_evidence_sha256="3" * 64,
        )
        with self.assertRaisesRegex(SkillProposalPromotionError, "not_approved"):
            self.verify()

    def test_changed_base_artifact_or_evidence_blocks_handoff(self):
        self.approve()
        with self.assertRaisesRegex(SkillProposalPromotionError, "base_manifest_changed"):
            self.verify(current_base_manifest_sha256="4" * 64)
        stored_path = (
            self.root / "immutable-artifacts" / self.staged["artifact_id"][:2]
            / self.staged["artifact_id"][2:]
        )
        stored_path.chmod(0o600)
        stored_path.write_bytes(b"tampered")
        with self.assertRaisesRegex(SkillProposalPromotionError, "artifact_or_evidence"):
            self.verify()

    def test_evidence_must_match_reviewed_digest_set(self):
        self.approve()
        (self.root / "evidence" / "tests.txt").write_bytes(b"replacement report")
        with self.assertRaisesRegex(SkillProposalPromotionError, "proposal_evidence_digest_mismatch"):
            self.verify()

    def test_wrong_evidence_count_is_rejected(self):
        self.approve()
        with self.assertRaisesRegex(SkillProposalPromotionError, "evidence_path_count"):
            self.verify(evidence_relative_paths=[])

    def test_owner_scope_is_enforced(self):
        self.approve()
        with self.assertRaises(KeyError):
            self.verify(owner_id="owner-b")


if __name__ == "__main__":
    unittest.main()
