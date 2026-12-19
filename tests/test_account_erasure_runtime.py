import asyncio
import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryConsentStore
from core.account_erasure_ledger import AccountErasureLedger
from core.account_erasure_runtime import build_account_erasure_scheduler
from core.auth import BuiltInAuthService
from core.conversation_store import ConversationStore
from core.owner_memory_service import OwnerMemoryService
from learning.service import OwnerLearningService


class AccountErasureRuntimeCompositionTests(unittest.TestCase):
    def test_scheduler_composes_owner_services_with_exact_shared_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"),
                password_iterations=100_000,
            )
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            conversations = ConversationStore(root / "conversations.sqlite3")
            memory = OwnerMemoryService(
                root / "owner-memory",
                MemoryConsentStore(root / "memory-consent.json"),
                work_fence_store=conversations,
            )
            learning = OwnerLearningService(
                root / "learning",
                work_fence_store=conversations,
            )

            scheduler = build_account_erasure_scheduler(
                ledger=ledger,
                auth_service=auth,
                conversation_store=conversations,
                worker_id="yuki-erasure-worker",
                owner_memory_service=memory,
                learning_service=learning,
                interval_seconds=15,
                request_limit=7,
            )
            try:
                supervisor = scheduler.supervisor
                coordinator = supervisor.coordinator_for_owner("alice")
                self.assertIs(coordinator.ledger, ledger)
                self.assertIs(coordinator.auth_service, auth)
                self.assertIs(coordinator.conversation_store, conversations)
                self.assertIs(coordinator.owner_memory_service, memory)
                self.assertIs(coordinator.learning_service, learning)
                self.assertEqual(coordinator.worker_id, "yuki-erasure-worker")
                self.assertEqual(scheduler.interval_seconds, 15.0)
                self.assertEqual(supervisor.request_limit, 7)
            finally:
                asyncio.run(scheduler.close())
                conversations.close()
                auth.close()

    def test_scheduler_rejects_owner_adapter_bound_to_foreign_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"),
                password_iterations=100_000,
            )
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            conversations = ConversationStore(root / "conversations.sqlite3")
            foreign = ConversationStore(root / "foreign.sqlite3")
            memory = OwnerMemoryService(
                root / "owner-memory",
                MemoryConsentStore(root / "memory-consent.json"),
                work_fence_store=foreign,
            )
            try:
                with self.assertRaisesRegex(
                    ValueError,
                    "memory_erasure_requires_same_trusted_conversation_fence_store",
                ):
                    build_account_erasure_scheduler(
                        ledger=ledger,
                        auth_service=auth,
                        conversation_store=conversations,
                        worker_id="yuki-erasure-worker",
                        owner_memory_service=memory,
                    )
            finally:
                foreign.close()
                conversations.close()
                auth.close()

    def test_scheduler_requires_trusted_worker_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"),
                password_iterations=100_000,
            )
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            conversations = ConversationStore(root / "conversations.sqlite3")
            try:
                for worker_id in ("", " worker ", "bad\\nworker"):
                    with self.subTest(worker_id=worker_id):
                        with self.assertRaisesRegex(
                            ValueError,
                            "trusted_worker_id_required",
                        ):
                            build_account_erasure_scheduler(
                                ledger=ledger,
                                auth_service=auth,
                                conversation_store=conversations,
                                worker_id=worker_id,
                            )
            finally:
                conversations.close()
                auth.close()


if __name__ == "__main__":
    unittest.main()
