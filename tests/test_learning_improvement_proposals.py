"""Tests for owner-isolated, consent-gated improvement proposals."""
import json
import tempfile
import unittest
from pathlib import Path

from learning.improvement_proposals import (
    ImprovementProposalError, ImprovementProposalStore,
)
from learning.service import OwnerLearningService


class ImprovementProposalStoreTests(unittest.TestCase):
    def _summary(self):
        return {
            "total": 5,
            "by_outcome": {
                "success": 0, "partial": 0, "failure": 5, "user_corrected": 0,
            },
            "by_task_type": {
                "workflow": {
                    "success": 0, "partial": 0, "failure": 5, "user_corrected": 0,
                },
            },
            "training_eligible_signals": 0,
            "contains_conversation_content": False,
        }

    def test_generation_is_idempotent_and_evidence_bound(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ImprovementProposalStore(Path(folder) / "proposals.json")
            first = store.generate(self._summary())
            second = store.generate(self._summary())
            self.assertEqual(first, second)
            self.assertEqual(len(store.list_proposals()), 1)
            self.assertEqual(first[0].sample_count, 5)
            self.assertEqual(first[0].failure_count, 5)
            self.assertEqual(len(first[0].evidence_digest), 64)

    def test_dismissal_is_terminal_and_does_not_approve_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ImprovementProposalStore(Path(folder) / "proposals.json")
            proposal = store.generate(self._summary())[0]
            dismissed = store.dismiss(proposal.proposal_id, actor_id="owner")
            self.assertEqual(dismissed.status, "dismissed")
            self.assertEqual(store.list_proposals(), [])
            self.assertEqual(store.list_proposals(status="dismissed"), [dismissed])
            with self.assertRaisesRegex(ImprovementProposalError, "not_pending"):
                store.dismiss(proposal.proposal_id, actor_id="owner")

    def test_malformed_store_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "proposals.json"
            corrupt = '{"schema_version":1,"proposals":'
            path.write_text(corrupt, encoding="utf-8")
            store = ImprovementProposalStore(path)
            with self.assertRaisesRegex(ImprovementProposalError, "malformed"):
                store.generate(self._summary())
            self.assertEqual(path.read_text(encoding="utf-8"), corrupt)

    def test_oversized_store_is_rejected_without_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "proposals.json"
            oversized = b"x" * (5_000_001)
            path.write_bytes(oversized)
            store = ImprovementProposalStore(path)
            with self.assertRaisesRegex(ImprovementProposalError, "too_large"):
                store.list_proposals()
            self.assertEqual(path.stat().st_size, len(oversized))

    def test_symlink_store_is_rejected_without_touching_target(self):
        import os
        if os.name != "posix":
            self.skipTest("symlink protections are platform-specific")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "target.json"
            link = Path(folder) / "proposals.json"
            target.write_text('{"private":"untouched"}', encoding="utf-8")
            try:
                link.symlink_to(target)
            except OSError as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")
            store = ImprovementProposalStore(link)
            with self.assertRaisesRegex(ImprovementProposalError, "path_unsafe"):
                store.list_proposals()
            self.assertEqual(target.read_text(encoding="utf-8"), '{"private":"untouched"}')

    def test_hardlinked_store_is_rejected(self):
        import os
        if os.name != "posix":
            self.skipTest("hard-link protections are platform-specific")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "proposals.json"
            alias = Path(folder) / "alias.json"
            path.write_text('{"schema_version":1,"proposals":[]}', encoding="utf-8")
            try:
                os.link(path, alias)
            except OSError as exc:
                self.skipTest(f"hard-link creation unavailable: {exc}")
            with self.assertRaisesRegex(
                ImprovementProposalError, "path_unsafe",
            ):
                ImprovementProposalStore(path).list_proposals()

    def test_invalid_aggregate_cannot_generate_proposals(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ImprovementProposalStore(Path(folder) / "proposals.json")
            with self.assertRaises(ValueError):
                store.generate({"total": 5, "contains_conversation_content": True})

    def test_tampered_proposal_identifier_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "proposals.json"
            store = ImprovementProposalStore(path)
            proposal = store.generate(self._summary())[0]
            data = json.loads(path.read_text(encoding="utf-8"))
            data["proposals"][0]["proposal_id"] = "insight-" + ("0" * 20)
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ImprovementProposalError, "record_invalid"):
                store.list_proposals()


class OwnerImprovementProposalTests(unittest.TestCase):
    def test_proposals_are_owner_scoped_and_erased_on_consent_revocation(self):
        with tempfile.TemporaryDirectory() as folder:
            service = OwnerLearningService(Path(folder) / "learning")
            for owner in ("alice", "bob"):
                service.set_consent(
                    owner, local_learning=True, model_training=False, confirm=True,
                )
            for index in range(5):
                service.record_task_outcome(
                    "alice", "failure", source_event_id=f"alice-failure-{index}",
                )
            proposals = service.generate_improvement_proposals("alice")
            self.assertEqual(len(proposals), 1)
            self.assertEqual(service.list_improvement_proposals("bob"), [])
            self.assertEqual(len(service.list_improvement_proposals("alice")), 1)

            dismissed = service.dismiss_improvement_proposal(
                "alice", proposals[0].proposal_id,
            )
            self.assertEqual(dismissed.status, "dismissed")
            service.set_consent(
                "alice", local_learning=False, model_training=False, confirm=True,
            )
            self.assertEqual(service.list_improvement_proposals("alice"), [])
            self.assertEqual(service.generate_improvement_proposals("alice"), [])
            self.assertEqual(service.list_improvement_proposals("bob"), [])


if __name__ == "__main__":
    unittest.main()
