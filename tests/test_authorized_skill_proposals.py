"""Session and role authorization tests for skill proposal operations."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from core.auth import BuiltInAuthService, AuthenticationError
from core.authorized_skill_proposals import (
    AuthorizedSkillProposalService,
    SkillProposalAuthorizationError,
)
from core.skill_improvement_proposals import SkillImprovementProposalStore
from core.skill_proposal_evidence import SkillProposalEvidenceVerifier
from core.skill_artifact_store import ImmutableSkillArtifactStore
from core.skill_proposal_promotion_gate import SkillProposalPromotionGate


class AuthorizedSkillProposalServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.auth.bootstrap_admin("admin-user", "admin-password-123")
        self.auth.create_account("author-user", "author-password-123")
        self.admin_session = self.auth.authenticate("admin-user", "admin-password-123")
        self.author_session = self.auth.authenticate("author-user", "author-password-123")
        self.store = SkillImprovementProposalStore(root / "proposals.sqlite3")
        self.verifier = SkillProposalEvidenceVerifier(root)
        self.artifact_store = ImmutableSkillArtifactStore(root / "immutable-artifacts")
        self.staged_artifact = self.artifact_store.stage(b"safe proposal bytes")
        self.gate = SkillProposalPromotionGate(
            self.store, self.verifier, artifact_store=self.artifact_store,
        )
        self.service = AuthorizedSkillProposalService(self.auth, self.store, self.gate)
        (root / "artifacts").mkdir()
        (root / "evidence").mkdir()
        self.artifact = b"safe proposal bytes"
        self.evidence = b"reviewed test evidence"
        (root / "artifacts" / "candidate.py").write_bytes(self.artifact)
        (root / "evidence" / "test.txt").write_bytes(self.evidence)
        self.base_digest = "1" * 64
        self.artifact_digest = hashlib.sha256(self.artifact).hexdigest()
        self.evidence_digest = hashlib.sha256(self.evidence).hexdigest()
        self.proposal = self.service.submit(
            self.author_session.token,
            skill_name="helper", base_manifest_sha256=self.base_digest,
            proposed_artifact_sha256=self.artifact_digest, version=1,
            rationale="reliability",
            evidence=[{"kind": "test", "sha256": self.evidence_digest}],
        )

    def test_submit_derives_owner_and_author_from_session(self):
        self.assertEqual(self.proposal["owner_id"], self.author_session.user.user_id)
        self.assertEqual(self.proposal["author_id"], self.author_session.user.user_id)
        with self.assertRaisesRegex(ValueError, "server_derived"):
            self.service.submit(
                self.author_session.token, owner_id="victim",
                skill_name="helper", base_manifest_sha256=self.base_digest,
                proposed_artifact_sha256=self.artifact_digest, version=2,
                rationale="reliability",
                evidence=[{"kind": "test", "sha256": self.evidence_digest}],
            )

    def test_user_cannot_review_or_verify_as_operator(self):
        with self.assertRaises(SkillProposalAuthorizationError):
            self.service.review(
                self.author_session.token, owner_id=self.proposal["owner_id"],
                proposal_id=self.proposal["proposal_id"], decision="approved",
                review_evidence_sha256="2" * 64,
            )
        with self.assertRaises(SkillProposalAuthorizationError):
            self.service.verify_for_operator(
                self.author_session.token, owner_id=self.proposal["owner_id"],
                proposal_id=self.proposal["proposal_id"],
                current_base_manifest_sha256=self.base_digest,
                artifact_id=self.staged_artifact["artifact_id"],
                evidence_relative_paths=["evidence/test.txt"],
            )

    def test_admin_independent_review_and_operator_preflight(self):
        approved = self.service.review(
            self.admin_session.token, owner_id=self.proposal["owner_id"],
            proposal_id=self.proposal["proposal_id"], decision="approved",
            review_evidence_sha256="3" * 64,
        )
        self.assertEqual(approved["status"], "approved")
        result = self.service.verify_for_operator(
            self.admin_session.token, owner_id=self.proposal["owner_id"],
            proposal_id=self.proposal["proposal_id"],
            current_base_manifest_sha256=self.base_digest,
            artifact_id=self.staged_artifact["artifact_id"],
            evidence_relative_paths=["evidence/test.txt"],
        )
        self.assertTrue(result["eligible_for_operator_review"])
        self.assertFalse(result["registered"])
        self.assertFalse(result["activated"])
        self.assertFalse(result["execution_permitted"])

    def test_admin_cannot_review_own_proposal(self):
        admin_proposal = self.service.submit(
            self.admin_session.token,
            skill_name="admin_helper", base_manifest_sha256=self.base_digest,
            proposed_artifact_sha256=hashlib.sha256(b"admin candidate").hexdigest(),
            version=1, rationale="reliability",
            evidence=[{"kind": "test", "sha256": self.evidence_digest}],
        )
        with self.assertRaisesRegex(SkillProposalAuthorizationError, "independent_reviewer"):
            self.service.review(
                self.admin_session.token, owner_id=admin_proposal["owner_id"],
                proposal_id=admin_proposal["proposal_id"], decision="approved",
                review_evidence_sha256="4" * 64,
            )

    def test_owner_reads_are_isolated_and_sessions_are_required(self):
        self.assertEqual(len(self.service.list_mine(self.author_session.token)), 1)
        self.assertEqual(self.service.list_mine(self.admin_session.token), ())
        self.assertIsNone(self.service.get_mine(
            self.admin_session.token, proposal_id=self.proposal["proposal_id"],
        ))
        with self.assertRaises(SkillProposalAuthorizationError):
            self.service.list_mine("not-a-session")
        self.auth.revoke_session(self.author_session.token)
        with self.assertRaises(SkillProposalAuthorizationError):
            self.service.list_mine(self.author_session.token)


if __name__ == "__main__":
    unittest.main()
