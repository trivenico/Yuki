"""Tests for versioned, human-reviewed skill improvement proposals."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from core.skill_improvement_proposals import (
    SkillImprovementProposalStore,
    SkillProposalError,
)


class SkillImprovementProposalStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SkillImprovementProposalStore(Path(self.temp.name) / "proposals.sqlite3")
        self.evidence = [{"kind": "test", "sha256": "a" * 64}]

    def submit(self, **overrides):
        values = {
            "owner_id": "owner-a",
            "author_id": "author-a",
            "skill_name": "research_assistant",
            "base_manifest_sha256": "1" * 64,
            "proposed_artifact_sha256": "2" * 64,
            "version": 2,
            "rationale": "reliability",
            "evidence": self.evidence,
        }
        values.update(overrides)
        return self.store.submit(**values)

    def test_submission_is_metadata_only_and_starts_pending(self):
        proposal = self.submit()
        self.assertEqual(proposal["status"], "pending_review")
        self.assertEqual(proposal["version"], 2)
        self.assertEqual(proposal["evidence"], self.evidence)
        self.assertNotIn("source", proposal)
        self.assertNotIn("code", proposal)
        events = self.store.list_events(
            owner_id="owner-a", proposal_id=proposal["proposal_id"],
        )
        self.assertEqual([item["event_type"] for item in events], ["submitted"])

    def test_author_cannot_review_own_proposal(self):
        proposal = self.submit()
        with self.assertRaisesRegex(SkillProposalError, "author_cannot_review"):
            self.store.review(
                owner_id="owner-a", proposal_id=proposal["proposal_id"],
                reviewer_id="author-a", decision="approved",
                review_evidence_sha256="3" * 64,
            )
        self.assertEqual(
            self.store.get(owner_id="owner-a", proposal_id=proposal["proposal_id"])["status"],
            "pending_review",
        )

    def test_independent_reviewer_approves_exact_digest_and_no_activation(self):
        proposal = self.submit()
        reviewed = self.store.review(
            owner_id="owner-a", proposal_id=proposal["proposal_id"],
            reviewer_id="reviewer-b", decision="approved",
            review_evidence_sha256="3" * 64,
        )
        self.assertEqual(reviewed["status"], "approved")
        self.assertEqual(reviewed["reviewer_id"], "reviewer-b")
        self.assertEqual(reviewed["proposed_artifact_sha256"], "2" * 64)
        self.assertNotIn("activated", reviewed)
        with self.assertRaisesRegex(SkillProposalError, "not_pending_review"):
            self.store.review(
                owner_id="owner-a", proposal_id=proposal["proposal_id"],
                reviewer_id="reviewer-c", decision="rejected",
                review_evidence_sha256="4" * 64,
            )

    def test_rejection_and_rollback_are_audited_transitions(self):
        rejected = self.submit()
        rejected = self.store.review(
            owner_id="owner-a", proposal_id=rejected["proposal_id"],
            reviewer_id="reviewer-b", decision="rejected",
            review_evidence_sha256="3" * 64,
        )
        self.assertEqual(rejected["status"], "rejected")
        approved = self.submit(
            proposed_artifact_sha256="5" * 64,
            base_manifest_sha256="6" * 64,
            version=3,
        )
        approved = self.store.review(
            owner_id="owner-a", proposal_id=approved["proposal_id"],
            reviewer_id="reviewer-b", decision="approved",
            review_evidence_sha256="7" * 64,
        )
        rolled_back = self.store.mark_rolled_back(
            owner_id="owner-a", proposal_id=approved["proposal_id"],
            actor_id="operator-c", rollback_evidence_sha256="8" * 64,
        )
        self.assertEqual(rolled_back["status"], "rolled_back")
        self.assertEqual(
            [event["event_type"] for event in self.store.list_events(
                owner_id="owner-a", proposal_id=approved["proposal_id"],
            )],
            ["submitted", "approved", "rolled_back"],
        )

    def test_owner_isolation_and_bounded_listing(self):
        proposal = self.submit()
        self.assertIsNone(self.store.get(
            owner_id="owner-b", proposal_id=proposal["proposal_id"],
        ))
        self.assertEqual(self.store.list_owner(owner_id="owner-b"), ())
        with self.assertRaises(SkillProposalError):
            self.store.list_owner(owner_id="owner-a", limit=101)

    def test_rejects_invalid_digest_evidence_version_and_rationale(self):
        for kwargs in (
            {"base_manifest_sha256": "not-a-digest"},
            {"proposed_artifact_sha256": "1" * 64},
            {"version": True},
            {"rationale": "autonomous_self_modification"},
            {"evidence": []},
            {"evidence": [{"kind": "test", "sha256": "bad"}]},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(SkillProposalError):
                self.submit(**kwargs)

    def test_owner_skill_version_is_unique(self):
        self.submit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.submit(author_id="author-c")

    def test_unhashable_decision_and_rationale_are_rejected_cleanly(self):
        with self.assertRaises(SkillProposalError):
            self.submit(rationale=["not", "a", "category"])
        proposal = self.submit()
        with self.assertRaises(SkillProposalError):
            self.store.review(
                owner_id="owner-a", proposal_id=proposal["proposal_id"],
                reviewer_id="reviewer-b", decision=["approved"],
                review_evidence_sha256="3" * 64,
            )

    def test_audit_rows_are_immutable(self):
        proposal = self.submit()
        with closing(sqlite3.connect(self.store.database)) as db, db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE skill_improvement_proposal_events SET event_type='tampered'",
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM skill_improvement_proposal_events")
        self.assertEqual(
            self.store.list_events(owner_id="owner-a", proposal_id=proposal["proposal_id"])[0]["event_type"],
            "submitted",
        )


if __name__ == "__main__":
    unittest.main()
