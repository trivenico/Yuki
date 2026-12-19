"""Tests for deterministic successor evidence byte verification."""
import hashlib
from types import SimpleNamespace
import unittest

from automation.successor_review_evidence_verifier import (
    SuccessorReviewEvidenceVerificationError,
    SuccessorReviewEvidenceVerifier,
)
from automation.successor_review_manifest import (
    canonical_manifest_digest,
    proposal_manifest_binding,
)


class FakeEvidenceStore:
    def __init__(self, content, source_task_id="source-task"):
        self.content = content
        self.source_task_id = source_task_id
        self.calls = []

    def resolve_for_review(self, **kwargs):
        self.calls.append(kwargs)
        digest = hashlib.sha256(self.content).hexdigest()
        return SimpleNamespace(
            metadata=SimpleNamespace(
                evidence_ref=kwargs["evidence_ref"],
                source_task_id=self.source_task_id,
                sha256=digest,
                size_bytes=len(self.content),
            ),
            content=self.content,
        )


class SuccessorReviewEvidenceVerifierTests(unittest.TestCase):
    def setUp(self):
        self.content = b'{"result":"verified"}'
        self.digest = hashlib.sha256(self.content).hexdigest()
        self.manifest = ((
            "criterion-1", "evidence-1", self.digest,
            "The artifact satisfies the approved criterion.",
        ),)
        binding = proposal_manifest_binding(
            owner_id="owner-1", mission_id="mission-1", plan_id="plan-1", subtask_id="build",
            executor_agent_id="builder", reviewer_agent_id="reviewer",
            evidence_refs=("evidence-1",), supersedes_review_id="review-old",
            supersedes_decision_digest="a" * 64, source_task_id="source-task",
            mission_version=7,
        )
        self.proposal = SimpleNamespace(
            owner_id="owner-1", successor_review_id="review-successor",
            manifest_digest=canonical_manifest_digest(binding=binding, manifest=self.manifest),
            evidence_manifest=self.manifest, evidence_refs=("evidence-1",),
            mission_id="mission-1", plan_id="plan-1", subtask_id="build", executor_agent_id="builder",
            reviewer_agent_id="reviewer", supersedes_review_id="review-old",
            supersedes_decision_digest="a" * 64, source_task_id="source-task",
            mission_version=7,
        )
        assessment = SimpleNamespace(
            criterion_id="criterion-1", evidence_refs=("evidence-1",),
            acceptance_statement="The artifact satisfies the approved criterion.",
        )
        self.decision = SimpleNamespace(
            owner_id="owner-1", review_id="review-successor",
            mission_id="mission-1", manifest_digest=self.proposal.manifest_digest, assessments=(assessment,),
        )
        self.scope = {
            "owner_id": "owner-1", "mission_id": "mission-1", "plan_id": "plan-1", "subtask_id": "build",
            "executor_agent_id": "builder", "source_task_id": "source-task",
            "mission_version": 7, "source_task_state": "succeeded",
            "evidence_manifest": self.manifest,
        }

    def test_verifies_exact_stored_bytes_and_approved_scope(self):
        store = FakeEvidenceStore(self.content)
        verifier = SuccessorReviewEvidenceVerifier(store, live_scope=lambda owner, proposal: self.scope)
        self.assertTrue(verifier("owner-1", self.proposal, self.decision))
        self.assertEqual(len(store.calls), 1)
        self.assertEqual(store.calls[0]["expected_sha256"], self.digest)

    def test_rejects_wrong_content_even_when_metadata_claims_expected_digest(self):
        expected_digest = self.digest
        class ForgedStore:
            def resolve_for_review(self, **kwargs):
                return SimpleNamespace(
                    metadata=SimpleNamespace(
                        evidence_ref="evidence-1", source_task_id="source-task",
                        sha256=expected_digest, size_bytes=5,
                    ),
                    content=b"wrong",
                )
        verifier = SuccessorReviewEvidenceVerifier(
            ForgedStore(), live_scope=lambda owner, proposal: self.scope,
        )
        with self.assertRaises(SuccessorReviewEvidenceVerificationError):
            verifier("owner-1", self.proposal, self.decision)

    def test_accepts_fresh_evidence_from_another_succeeded_task(self):
        store = FakeEvidenceStore(self.content, source_task_id="fresh-evidence-task")
        verifier = SuccessorReviewEvidenceVerifier(
            store, live_scope=lambda owner, proposal: self.scope,
        )
        self.assertTrue(verifier("owner-1", self.proposal, self.decision))
        self.assertEqual(store.calls[0]["evidence_ref"], "evidence-1")

    def test_rejects_cross_mission_proposal_decision_or_live_scope(self):
        wrong_decision = SimpleNamespace(**{**self.decision.__dict__, "mission_id": "mission-2"})
        verifier = SuccessorReviewEvidenceVerifier(
            FakeEvidenceStore(self.content), live_scope=lambda owner, proposal: self.scope,
        )
        with self.assertRaises(SuccessorReviewEvidenceVerificationError):
            verifier("owner-1", self.proposal, wrong_decision)
        changed = dict(self.scope, mission_id="mission-2")
        verifier = SuccessorReviewEvidenceVerifier(
            FakeEvidenceStore(self.content), live_scope=lambda owner, proposal: changed,
        )
        with self.assertRaises(SuccessorReviewEvidenceVerificationError):
            verifier("owner-1", self.proposal, self.decision)

    def test_rejects_changed_mission_version(self):
        changed = dict(self.scope, mission_version=8)
        verifier = SuccessorReviewEvidenceVerifier(
            FakeEvidenceStore(self.content), live_scope=lambda owner, proposal: changed,
        )
        with self.assertRaises(SuccessorReviewEvidenceVerificationError):
            verifier("owner-1", self.proposal, self.decision)

    def test_rejects_changed_live_acceptance_manifest(self):
        changed_manifest = ((
            "criterion-1", "evidence-1", self.digest, "Changed acceptance contract.",
        ),)
        changed = dict(self.scope, evidence_manifest=changed_manifest)
        verifier = SuccessorReviewEvidenceVerifier(
            FakeEvidenceStore(self.content), live_scope=lambda owner, proposal: changed,
        )
        with self.assertRaises(SuccessorReviewEvidenceVerificationError):
            verifier("owner-1", self.proposal, self.decision)


if __name__ == "__main__":
    unittest.main()
