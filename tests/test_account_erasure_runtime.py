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
from core.oauth_erasure_service import OAuthErasureService
from api.runtime import ConversationRuntime
from unittest.mock import AsyncMock, Mock
from types import SimpleNamespace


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

    def test_scheduler_requires_trusted_worker_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"),
                password_iterations=100_000,
            )
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            conversations = ConversationStore(root / "conversations.sqlite3")
            for worker_id in ("", " worker ", "bad" + chr(10) + "worker"):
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


    def test_conversation_runtime_configures_opt_in_supervision(self):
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
            application = SimpleNamespace(store=conversations, close=Mock())
            runtime = ConversationRuntime(
                AsyncMock(),
                application,
                rate_limit_database_path=auth.database_path,
                rate_limit_bucket_hasher=auth.rate_limit_bucket_hash,
                auth_service=auth,
                account_erasure_ledger=ledger,
                owner_memory_service=memory,
                learning_service=learning,
            )
            scheduler = runtime.configure_account_erasure_supervision(
                worker_id="host-yuki-erasure",
            )
            coordinator = scheduler.supervisor.coordinator_for_owner("alice")
            self.assertIs(coordinator.conversation_store, runtime.store)
            self.assertIs(coordinator.ledger, ledger)
            self.assertIs(coordinator.owner_memory_service, memory)
            self.assertIs(coordinator.learning_service, learning)
            asyncio.run(runtime.aclose())
            application.close.assert_called_once_with()

    def test_conversation_runtime_rejects_late_supervision_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"),
                password_iterations=100_000,
            )
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            conversations = ConversationStore(root / "conversations.sqlite3")
            runtime = ConversationRuntime(
                AsyncMock(),
                SimpleNamespace(store=conversations, close=Mock()),
                rate_limit_database_path=auth.database_path,
                rate_limit_bucket_hasher=auth.rate_limit_bucket_hash,
                auth_service=auth,
                account_erasure_ledger=ledger,
            )
            runtime._started = True
            with self.assertRaisesRegex(
                RuntimeError,
                "account_erasure_supervision_must_be_configured_before_startup",
            ):
                runtime.configure_account_erasure_supervision(
                    worker_id="host-yuki-erasure",
                )
            runtime.close()


    def test_runtime_uses_host_owned_oauth_erasure_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            conversations = ConversationStore(root / "conversations.sqlite3")
            oauth_service = Mock(spec=OAuthErasureService)
            oauth_service.work_fence_store = conversations
            runtime = ConversationRuntime(
                AsyncMock(),
                SimpleNamespace(store=conversations, close=Mock()),
                rate_limit_database_path=auth.database_path,
                rate_limit_bucket_hasher=auth.rate_limit_bucket_hash,
                auth_service=auth,
                account_erasure_ledger=ledger,
                oauth_erasure_service=oauth_service,
            )
            scheduler = runtime.configure_account_erasure_supervision(
                worker_id="host-yuki-erasure",
            )
            coordinator = scheduler.supervisor.coordinator_for_owner("alice")
            self.assertIs(coordinator.oauth_erasure_service, oauth_service)
            asyncio.run(runtime.aclose())

    def test_runtime_rejects_oauth_erasure_service_with_foreign_fence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            conversations = ConversationStore(root / "conversations.sqlite3")
            foreign = ConversationStore(root / "foreign.sqlite3")
            oauth_service = Mock(spec=OAuthErasureService)
            oauth_service.work_fence_store = foreign
            with self.assertRaisesRegex(
                ValueError,
                "oauth_erasure_requires_same_trusted_conversation_fence_store",
            ):
                ConversationRuntime(
                    AsyncMock(),
                    SimpleNamespace(store=conversations, close=Mock()),
                    rate_limit_database_path=auth.database_path,
                    rate_limit_bucket_hasher=auth.rate_limit_bucket_hash,
                    auth_service=auth,
                    account_erasure_ledger=ledger,
                    oauth_erasure_service=oauth_service,
                )


if __name__ == "__main__":
    unittest.main()
