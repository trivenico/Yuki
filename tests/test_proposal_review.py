"""Tests for structured specialist proposal reviews."""
import tempfile
import unittest
from pathlib import Path

from learning.improvement_proposals import ImprovementProposalStore
from learning.proposal_review import ProposalReviewEngine, ProposalReviewError


class ProposalReviewEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.proposals = ImprovementProposalStore(root / "proposals.json")
        self.engine = ProposalReviewEngine(
            root / "reviews.json", self.proposals,
            authorize=lambda reviewer_id, role, packet_id: reviewer_id in {role, role + "-agent", "one", "two"},
        )
        self.proposal = self.proposals.generate({
            "contains_conversation_content": False,
            "by_task_type": {"coding": {"success": 2, "failure": 4, "partial": 0, "user_corrected": 0}},
        })[0]

    def test_packet_is_deterministic_and_contains_all_review_roles(self):
        first = self.engine.create_packet(self.proposal.proposal_id)
        second = self.engine.create_packet(self.proposal.proposal_id)
        self.assertEqual(first, second)
        self.assertEqual(first.status, "pending")
        self.assertEqual(first.required_reviewers, ("security", "architecture", "testing", "evaluation"))
        self.assertEqual(len(first.proposal_digest), 64)

    def test_four_independent_opinions_complete_packet(self):
        packet = self.engine.create_packet(self.proposal.proposal_id)
        for role in ("security", "architecture", "testing", "evaluation"):
            packet = self.engine.submit_review(
                packet.packet_id, reviewer_role=role, reviewer_id=role + "-agent",
                verdict="pass", findings=("none",),
            )
        self.assertEqual(packet.status, "reviewed")
        self.assertEqual(len(packet.reviews), 4)

    def test_blocking_opinion_is_visible_and_stops_packet(self):
        packet = self.engine.create_packet(self.proposal.proposal_id)
        packet = self.engine.submit_review(
            packet.packet_id, reviewer_role="security", reviewer_id="security-agent",
            verdict="block", findings=("permission_risk", "privacy_risk"),
        )
        self.assertEqual(packet.status, "blocked")
        with self.assertRaises(ProposalReviewError):
            self.engine.submit_review(
                packet.packet_id, reviewer_role="architecture", reviewer_id="architect",
                verdict="pass", findings=("none",),
            )

    def test_dissent_remains_visible_after_all_reviews(self):
        packet = self.engine.create_packet(self.proposal.proposal_id)
        decisions = {
            "security": ("pass", ("none",)),
            "architecture": ("concerns", ("compatibility_risk",)),
            "testing": ("pass", ("none",)),
            "evaluation": ("pass", ("none",)),
        }
        for role, (verdict, findings) in decisions.items():
            packet = self.engine.submit_review(
                packet.packet_id, reviewer_role=role, reviewer_id=role,
                verdict=verdict, findings=findings,
            )
        self.assertEqual(packet.status, "reviewed")
        self.assertEqual([r.verdict for r in packet.reviews if r.reviewer_role == "architecture"], ["concerns"])

    def test_role_cannot_submit_twice_and_unknown_role_is_rejected(self):
        packet = self.engine.create_packet(self.proposal.proposal_id)
        self.engine.submit_review(packet.packet_id, reviewer_role="security",
                                  reviewer_id="one", verdict="pass", findings=("none",))
        with self.assertRaises(ProposalReviewError):
            self.engine.submit_review(packet.packet_id, reviewer_role="security",
                                      reviewer_id="two", verdict="pass", findings=("none",))
        with self.assertRaises(ProposalReviewError):
            self.engine.reviewer_brief("superuser")

    def test_review_brief_is_fixed_and_has_no_tool_permissions(self):
        brief = self.engine.reviewer_brief("security")
        self.assertIn("permission_scope", brief["criteria"])
        self.assertNotIn("tools", brief)
        self.assertNotIn("permissions", brief)

    def test_untrusted_reviewer_identity_is_rejected(self):
        packet = self.engine.create_packet(self.proposal.proposal_id)
        with self.assertRaises(ProposalReviewError):
            self.engine.submit_review(packet.packet_id, reviewer_role="security",
                                      reviewer_id="spoofed-user", verdict="pass", findings=("none",))

    def test_unknown_proposal_and_invalid_findings_fail_closed(self):
        with self.assertRaises(ProposalReviewError):
            self.engine.create_packet("insight-00000000000000000000")
        packet = self.engine.create_packet(self.proposal.proposal_id)
        with self.assertRaises(ProposalReviewError):
            self.engine.submit_review(packet.packet_id, reviewer_role="security",
                                      reviewer_id="x", verdict="pass", findings=("permission_risk",))

if __name__ == "__main__":
    unittest.main()