from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES, ErasureConflict
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore
from learning.service import OwnerLearningService


class OwnerLearningErasureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.owner = "owner-a"
        self.request_id = "learning-erasure-request-a"
        self.conversations = ConversationStore(str(self.root / "conversations.sqlite3"))
        self.service = OwnerLearningService(
            self.root / "learning", work_fence_store=self.conversations,
        )
        self.service.set_consent(
            self.owner, local_learning=True, model_training=True, confirm=True,
        )
        self.service.record_task_outcome(self.owner, "success")
        self.service.record_preference(
            self.owner, task_type="coding", preferred_strategy="plan_first",
            rejected_strategy="direct_edit", criterion="accuracy",
        )

    def test_erasure_requires_exact_durable_owner_fence(self):
        with self.assertRaises(PermissionError):
            self.service.erase_owner(self.owner, request_id=self.request_id)
        self.conversations.fence_owner_work(
            owner_id=self.owner, request_id="different-request",
        )
        with self.assertRaises(PermissionError):
            self.service.erase_owner(self.owner, request_id=self.request_id)
        self.assertEqual(self.service.summary(self.owner)["total"], 1)
        self.assertTrue(self.service.get_consent(self.owner)["local_learning"])

    def test_erasure_tombstones_both_ledgers_and_prevents_reconsent(self):
        self.conversations.fence_owner_work(
            owner_id=self.owner, request_id=self.request_id,
        )
        peer = OwnerLearningService(
            self.root / "learning", work_fence_store=self.conversations,
        )
        result = self.service.erase_owner(self.owner, request_id=self.request_id)
        self.assertTrue(result["verified"])
        self.assertTrue(result["tombstone_persisted"])
        self.assertTrue(result["evidence_ref"].startswith("owner-learning-erasure:"))
        self.assertEqual(self.service.summary(self.owner)["total"], 0)
        self.assertEqual(self.service.preference_summary(self.owner)["total_comparisons"], 0)
        self.assertEqual(self.service.get_consent(self.owner), {
            "local_learning": False, "model_training": False,
        })
        with self.assertRaises(PermissionError):
            self.service.set_consent(
                self.owner, local_learning=True, model_training=False, confirm=True,
            )
        with self.assertRaises(PermissionError):
            self.service.record_preference(
                self.owner, task_type="coding", preferred_strategy="plan_first",
                rejected_strategy="direct_edit",
            )
        with self.assertRaises(PermissionError):
            self.service.record_user_feedback(
                self.owner, task_type="coding", outcome="success", rating=5,
            )
        with self.assertRaises(PermissionError):
            peer.record_task_outcome(self.owner, "success")
        with self.assertRaises(PermissionError):
            peer.record_preference(
                self.owner, task_type="coding", preferred_strategy="plan_first",
                rejected_strategy="direct_edit",
            )
        replay = peer.erase_owner(self.owner, request_id=self.request_id)
        self.assertEqual(replay["evidence_ref"], result["evidence_ref"])
        with self.assertRaises(PermissionError):
            peer.erase_owner(self.owner, request_id="different-request")

    def test_unknown_namespace_files_block_before_tombstone(self):
        self.conversations.fence_owner_work(
            owner_id=self.owner, request_id=self.request_id,
        )
        namespace = self.service._owner_namespace(self.owner)
        unexpected = namespace / "unmanaged-export.json"
        unexpected.write_text("preserve", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "unmanaged_files"):
            self.service.erase_owner(self.owner, request_id=self.request_id)
        self.assertTrue(self.service.get_consent(self.owner)["local_learning"])
        self.assertEqual(self.service.summary(self.owner)["total"], 1)
        self.assertTrue(unexpected.exists())
        self.assertFalse(self.service._is_erased(self.owner))

    def test_coordinator_learning_stage_requires_prior_stages_and_records_evidence(self):
        auth = BuiltInAuthService(
            str(self.root / "auth.sqlite3"), password_iterations=100_000,
            session_ttl_seconds=3600, max_failed_logins=3, lockout_seconds=30,
        )
        account = auth.create_account("learning.owner", "A sufficiently long password 8!")
        ledger = AccountErasureLedger(self.root / "erasure.sqlite3")
        request = ledger.create_request(
            owner_id=account.user_id, idempotency_key="learning-erasure",
            actor_id=account.user_id, policy_version="privacy-v1",
        )
        service = OwnerLearningService(
            self.root / "coordinator-learning", work_fence_store=self.conversations,
        )
        service.set_consent(
            account.user_id, local_learning=True, model_training=False, confirm=True,
        )
        service.record_task_outcome(account.user_id, "success")
        coordinator = AccountErasureCoordinator(
            ledger, auth, worker_id="trusted-erasure-worker",
            conversation_store=self.conversations, learning_service=service,
        )
        with self.assertRaises(ErasureConflict):
            coordinator.run_learning_stage(
                owner_id=account.user_id, request_id=request["request_id"],
            )
        coordinator.run_session_revocation_stage(
            owner_id=account.user_id, request_id=request["request_id"],
        )
        coordinator.run_active_work_fence_stage(
            owner_id=account.user_id, request_id=request["request_id"],
        )
        coordinator.run_conversations_stage(
            owner_id=account.user_id, request_id=request["request_id"],
        )
        claim = ledger.claim_stage(
            owner_id=account.user_id, request_id=request["request_id"],
            stage_name=ERASURE_STAGES[3], worker_id="trusted-erasure-worker",
        )
        ledger.complete_stage(
            owner_id=account.user_id, request_id=request["request_id"],
            stage_name=ERASURE_STAGES[3], worker_id="trusted-erasure-worker",
            lease_token=claim["lease_token"], adapter_version="test-memory-adapter",
            evidence_ref="test-memory-erasure:evidence",
        )
        result = coordinator.run_learning_stage(
            owner_id=account.user_id, request_id=request["request_id"],
        )
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["evidence_ref"].startswith("owner-learning-erasure:"))
        replay = coordinator.run_learning_stage(
            owner_id=account.user_id, request_id=request["request_id"],
        )
        self.assertTrue(replay["idempotent_replay"])
        stage = ledger.get_request(
            owner_id=account.user_id, request_id=request["request_id"],
        )["stages"][4]
        self.assertEqual(stage["status"], "completed")
        self.assertEqual(stage["adapter_version"], "owner-learning-erasure-v1")


if __name__ == "__main__":
    unittest.main()
