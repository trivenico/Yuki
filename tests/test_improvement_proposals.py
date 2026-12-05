"""Tests for durable aggregate-only improvement proposals."""
import json
import tempfile
import unittest
from pathlib import Path

from learning.improvement_proposals import ImprovementProposalError, ImprovementProposalStore


class ImprovementProposalStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "proposals.json"
        self.store = ImprovementProposalStore(self.path)
        self.summary = {
            "contains_conversation_content": False,
            "by_task_type": {
                "coding": {"success": 2, "partial": 7, "failure": 3, "user_corrected": 1},
                "research": {"success": 9, "partial": 0, "failure": 1, "user_corrected": 0},
            },
        }

    def test_repeated_generation_is_idempotent(self):
        first = self.store.generate(self.summary, min_samples=5, failure_threshold=0.4)
        second = self.store.generate(self.summary, min_samples=5, failure_threshold=0.4)
        self.assertEqual(first, second)
        self.assertEqual(len(self.store.list_proposals()), 1)

    def test_proposal_contains_only_aggregate_evidence(self):
        result = self.store.generate(self.summary)
        self.assertEqual(len(result), 1)
        proposal = result[0]
        self.assertEqual(proposal.kind, "workflow")
        self.assertEqual(proposal.task_type, "coding")
        self.assertEqual(proposal.sample_count, 6)
        self.assertEqual(proposal.failure_count, 4)
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("conversation", raw)
        self.assertNotIn("prompt", raw)
        self.assertNotIn("transcript", raw)

    def test_untrusted_extra_summary_fields_are_not_persisted(self):
        summary = {**self.summary, "private_prompt": "do not persist this secret text"}
        self.store.generate(summary)
        self.assertNotIn("do not persist", self.path.read_text(encoding="utf-8"))

    def test_dismissal_is_a_separate_non_code_decision(self):
        proposal = self.store.generate(self.summary)[0]
        dismissed = self.store.dismiss(proposal.proposal_id, actor_id="owner")
        self.assertEqual(dismissed.status, "dismissed")
        self.assertEqual(self.store.list_proposals(status="proposed"), [])
        self.assertEqual(len(self.store.list_proposals(status="dismissed")), 1)
        with self.assertRaises(ImprovementProposalError):
            self.store.dismiss(proposal.proposal_id, actor_id="owner")

    def test_invalid_operator_and_unknown_proposal_are_rejected(self):
        proposal = self.store.generate(self.summary)[0]
        with self.assertRaises(ImprovementProposalError):
            self.store.dismiss(proposal.proposal_id, actor_id="")
        with self.assertRaises(ImprovementProposalError):
            self.store.dismiss("insight-00000000000000000000", actor_id="owner")

    def test_malformed_existing_store_fails_closed(self):
        self.path.write_text(json.dumps({"schema_version": 99, "proposals": []}), encoding="utf-8")
        with self.assertRaises(ImprovementProposalError):
            self.store.list_proposals()

    def test_invalid_filters_and_limits_are_rejected(self):
        with self.assertRaises(ImprovementProposalError):
            self.store.list_proposals(status="active")
        with self.assertRaises(ImprovementProposalError):
            self.store.list_proposals(limit=501)

if __name__ == "__main__":
    unittest.main()