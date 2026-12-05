"""Tests for the owner-scoped independent-review proposal store."""
import tempfile
import unittest
from pathlib import Path

from automation.independent_review_store import (
    IndependentReviewConflict,
    IndependentReviewProposalStore,
)


class IndependentReviewProposalStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.path = str(Path(self.temp_dir.name) / "reviews.sqlite3")
        self.allowed = {"alice"}
        self.store = IndependentReviewProposalStore(
            self.path,
            authorize=lambda actor, action, resource: actor in self.allowed
            and action in {
                "agent:review:propose", "agent:review:read", "agent:review:approve",
            },
        )

    def create(self):
        return self.store.create(
            owner_id="alice", plan_id="plan-123", subtask_id="research",
            executor_agent_id="researcher", reviewer_agent_id="reviewer",
            evidence_refs=("artifact-report", "artifact-test-log"),
        )

    def test_create_is_idempotent_and_digest_binds_reviewer_and_evidence_scope(self):
        first = self.create()
        replay = self.create()
        self.assertEqual(first.review_id, replay.review_id)
        self.assertEqual(first.evidence_manifest_digest, replay.evidence_manifest_digest)
        self.assertEqual(first.status, "pending_approval")
        self.assertEqual(first.version, 1)
        self.assertEqual(first.evidence_refs, ("artifact-report", "artifact-test-log"))

    def test_executor_cannot_review_own_work(self):
        with self.assertRaises(ValueError):
            self.store.create(
                owner_id="alice", plan_id="plan-123", subtask_id="research",
                executor_agent_id="same-agent", reviewer_agent_id="same-agent",
                evidence_refs=("artifact-report",),
            )

    def test_approval_is_digest_and_version_bound_and_does_not_create_task(self):
        proposal = self.create()
        approved = self.store.approve(
            owner_id="alice", review_id=proposal.review_id,
            expected_digest=proposal.evidence_manifest_digest,
            expected_version=proposal.version,
        )
        self.assertEqual(approved.status, "approved_pending_task")
        self.assertEqual(approved.version, 2)
        self.assertEqual(approved.approved_by, "alice")
        self.assertIsNotNone(approved.approved_at)
        with self.assertRaises(IndependentReviewConflict):
            self.store.approve(
                owner_id="alice", review_id=proposal.review_id,
                expected_digest=proposal.evidence_manifest_digest,
                expected_version=proposal.version,
            )

    def test_changed_evidence_digest_cannot_be_approved(self):
        proposal = self.create()
        with self.assertRaises(IndependentReviewConflict):
            self.store.approve(
                owner_id="alice", review_id=proposal.review_id,
                expected_digest="0" * 64, expected_version=proposal.version,
            )

    def test_owner_isolation_and_authorization_fail_closed(self):
        proposal = self.create()
        with self.assertRaises(KeyError):
            self.store.get(owner_id="mallory", review_id=proposal.review_id)
        with self.assertRaises(PermissionError):
            self.store.approve(
                owner_id="mallory", review_id=proposal.review_id,
                expected_digest=proposal.evidence_manifest_digest,
                expected_version=proposal.version,
            )

    def test_rejection_is_terminal_and_versioned(self):
        proposal = self.create()
        rejected = self.store.reject(
            owner_id="alice", review_id=proposal.review_id,
            expected_digest=proposal.evidence_manifest_digest,
            expected_version=proposal.version,
        )
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(rejected.version, 2)
        with self.assertRaises(IndependentReviewConflict):
            self.store.approve(
                owner_id="alice", review_id=proposal.review_id,
                expected_digest=proposal.evidence_manifest_digest,
                expected_version=rejected.version,
            )

    def test_evidence_references_are_bounded_unique_identifiers(self):
        with self.assertRaises(ValueError):
            self.store.create(
                owner_id="alice", plan_id="plan-123", subtask_id="research",
                executor_agent_id="researcher", reviewer_agent_id="reviewer",
                evidence_refs=("artifact-report", "artifact-report"),
            )
        with self.assertRaises(ValueError):
            self.store.create(
                owner_id="alice", plan_id="plan-123", subtask_id="research",
                executor_agent_id="researcher", reviewer_agent_id="reviewer",
                evidence_refs=("../private/file",),
            )


if __name__ == "__main__":
    unittest.main()
