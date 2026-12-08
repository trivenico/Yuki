"""Tests for the owner-scoped independent-review proposal store."""
import os
import stat
import tempfile
import unittest
from pathlib import Path

from core.sqlite_file_security import SQLitePathSecurityError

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
            evidence_manifest=(
                ("report", "artifact-report", "a" * 64, "The report must answer the research question with traceable sources."),
                ("tests", "artifact-test-log", "b" * 64, "The test log must show all required tests passed."),
            ),
        )

    @unittest.skipUnless(os.name == "posix", "POSIX file mode assertion")
    def test_database_file_is_private(self):
        mode = stat.S_IMODE(Path(self.path).stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_database_symlink_is_rejected(self):
        target = Path(self.temp_dir.name) / "target.sqlite3"
        target.write_text("not a database", encoding="utf-8")
        link = Path(self.temp_dir.name) / "linked.sqlite3"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(SQLitePathSecurityError):
            IndependentReviewProposalStore(str(link), authorize=lambda *_: True)

    @unittest.skipUnless(os.name == "posix", "POSIX hard-link assertion")
    def test_database_hard_link_is_rejected(self):
        target = Path(self.temp_dir.name) / "linked-source.sqlite3"
        target.write_bytes(b"")
        alias = Path(self.temp_dir.name) / "linked-alias.sqlite3"
        try:
            os.link(target, alias)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(SQLitePathSecurityError):
            IndependentReviewProposalStore(str(target), authorize=lambda *_: True)

    def test_create_is_idempotent_and_digest_binds_reviewer_and_evidence_scope(self):
        first = self.create()
        replay = self.create()
        self.assertEqual(first.review_id, replay.review_id)
        self.assertEqual(first.evidence_manifest_digest, replay.evidence_manifest_digest)
        self.assertEqual(first.status, "pending_approval")
        self.assertEqual(first.version, 1)
        self.assertEqual(first.evidence_refs, ("artifact-report", "artifact-test-log"))

    def test_expected_hashes_are_part_of_the_immutable_manifest_digest(self):
        first = self.create()
        changed = self.store.create(
            owner_id="alice", plan_id="plan-123", subtask_id="research",
            executor_agent_id="researcher", reviewer_agent_id="reviewer",
            evidence_refs=("artifact-report", "artifact-test-log"),
            evidence_manifest=(
                ("report", "artifact-report", "c" * 64, "The report must answer the research question with traceable sources."),
                ("tests", "artifact-test-log", "b" * 64, "The test log must show all required tests passed."),
            ),
        )
        self.assertNotEqual(first.evidence_manifest_digest, changed.evidence_manifest_digest)
        self.assertNotEqual(first.review_id, changed.review_id)
        self.assertEqual(first.evidence_manifest[0][2], "a" * 64)

    def test_acceptance_statement_is_part_of_immutable_digest(self):
        first = self.create()
        changed = self.store.create(
            owner_id="alice", plan_id="plan-123", subtask_id="research",
            executor_agent_id="researcher", reviewer_agent_id="reviewer",
            evidence_refs=("artifact-report", "artifact-test-log"),
            evidence_manifest=(
                ("report", "artifact-report", "a" * 64, "A different approved report requirement."),
                ("tests", "artifact-test-log", "b" * 64, "The test log must show all required tests passed."),
            ),
        )
        self.assertNotEqual(first.evidence_manifest_digest, changed.evidence_manifest_digest)

    def test_executor_cannot_review_own_work(self):
        with self.assertRaises(ValueError):
            self.store.create(
                owner_id="alice", plan_id="plan-123", subtask_id="research",
                executor_agent_id="same-agent", reviewer_agent_id="same-agent",
                evidence_refs=("artifact-report",),
                evidence_manifest=(("report", "artifact-report", "a" * 64, "The report must answer the research question with traceable sources."),),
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
                evidence_manifest=(("report", "artifact-report", "a" * 64, "The report must answer the research question."),),
            )
        with self.assertRaises(ValueError):
            self.store.create(
                owner_id="alice", plan_id="plan-123", subtask_id="research",
                executor_agent_id="researcher", reviewer_agent_id="reviewer",
                evidence_refs=("../private/file",),
                evidence_manifest=(("report", "../private/file", "a" * 64, "The report must answer the research question."),),
            )


if __name__ == "__main__":
    unittest.main()
