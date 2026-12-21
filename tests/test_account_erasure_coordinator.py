import hashlib
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from core.account_erasure_coordinator import (
    AccountErasureCoordinator,
    SESSION_REVOCATION_ADAPTER_VERSION,
)
from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES, ErasureConflict
from core.conversation_store import ConversationConflict, ConversationStore
from core.auth import BuiltInAuthService
from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService


class AccountErasureCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        root = Path(self.tempdir.name)
        self.auth = BuiltInAuthService(
            str(root / "auth.sqlite3"), password_iterations=100_000,
            session_ttl_seconds=3600, max_failed_logins=3, lockout_seconds=30,
        )
        self.ledger = AccountErasureLedger(root / "erasure.sqlite3")
        self.owner = self.auth.create_account(
            "erasure.owner", "A sufficiently long password 8!",
        )
        self.auth.authenticate("erasure.owner", "A sufficiently long password 8!")
        self.request = self.ledger.create_request(
            owner_id=self.owner.user_id, idempotency_key="account-delete-once",
            actor_id=self.owner.user_id, policy_version="privacy-v1",
        )
        self.coordinator = AccountErasureCoordinator(
            self.ledger, self.auth, worker_id="trusted-erasure-worker",
        )

    def test_first_stage_disables_account_revokes_sessions_and_records_evidence(self):
        result = self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["evidence_ref"].startswith("auth-session-revocation:"))
        state = self.ledger.get_request(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        stage = state["stages"][0]
        self.assertEqual(stage["status"], "completed")
        self.assertEqual(stage["adapter_version"], SESSION_REVOCATION_ADAPTER_VERSION)
        self.assertEqual(stage["evidence_ref"], result["evidence_ref"])
        self.assertEqual(state["stages"][1]["status"], "pending")
        self.assertEqual(state["status"], "in_progress")

    def test_completed_stage_replay_is_idempotent_and_does_not_reclaim(self):
        first = self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        replay = self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(replay["status"], "completed")
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["evidence_ref"], first["evidence_ref"])

    def test_unknown_owner_is_blocked_without_claiming_success(self):
        request = self.ledger.create_request(
            owner_id="missing-owner", idempotency_key="missing-owner-delete",
            actor_id="operator", policy_version="privacy-v1",
        )
        result = self.coordinator.run_session_revocation_stage(
            owner_id="missing-owner", request_id=request["request_id"],
        )
        self.assertEqual(result["status"], "blocked")
        state = self.ledger.get_request(
            owner_id="missing-owner", request_id=request["request_id"],
        )
        self.assertEqual(state["stages"][0]["status"], "blocked")
        self.assertEqual(state["stages"][0]["reason_code"], "owner_not_found")
        self.assertNotEqual(state["status"], "completed")

    def test_foreign_owner_data_is_not_touched(self):
        other = self.auth.create_account(
            "other.owner", "A sufficiently long password 9!",
        )
        session = self.auth.authenticate(
            "other.owner", "A sufficiently long password 9!",
        )
        self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertIsNotNone(self.auth.resolve_session(session.token))
        digest = hashlib.sha256(session.token.encode("utf-8")).hexdigest()
        self.assertTrue(self.auth.resolve_session_hash(
            digest, expected_user_id=other.user_id,
        ))

    def test_auth_adapter_failure_is_recorded_without_persisting_exception_text(self):
        with patch.object(
            self.auth, "disable_and_revoke_sessions_for_erasure",
            side_effect=RuntimeError("sensitive-provider-detail"),
        ):
            with self.assertRaisesRegex(RuntimeError, "sensitive-provider-detail"):
                self.coordinator.run_session_revocation_stage(
                    owner_id=self.owner.user_id,
                    request_id=self.request["request_id"],
                )
        stage = self.ledger.get_request(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["status"], "failed")
        self.assertEqual(stage["reason_code"], "auth_adapter_error")
        self.assertNotIn("sensitive-provider-detail", str(stage))

    def test_malformed_auth_adapter_receipt_releases_stage_for_retry(self):
        with patch.object(
            self.auth, "disable_and_revoke_sessions_for_erasure", return_value=None,
        ):
            with self.assertRaisesRegex(TypeError, "auth_adapter_invalid_receipt"):
                self.coordinator.run_session_revocation_stage(
                    owner_id=self.owner.user_id,
                    request_id=self.request["request_id"],
                )
        stage = self.ledger.get_request(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )["stages"][0]
        self.assertEqual(stage["status"], "failed")
        self.assertEqual(stage["reason_code"], "auth_adapter_error")
        # Lease internals are intentionally absent from the public request
        # projection. Prove release behavior through the supported claim API.
        retry_claim = self.ledger.claim_stage(
            owner_id=self.owner.user_id,
            request_id=self.request["request_id"],
            stage_name="session_revocation",
            worker_id="retry-worker",
        )
        self.assertEqual(retry_claim["worker_id"], "retry-worker")
        self.assertTrue(retry_claim["lease_token"])

    def test_auth_receipt_rejects_boolean_or_float_zero_session_count(self):
        for invalid_count in (False, 0.0):
            with self.subTest(remaining_unrevoked_sessions=invalid_count), patch.object(
                self.auth,
                "disable_and_revoke_sessions_for_erasure",
                return_value={
                    "owner_found": True,
                    "disabled": True,
                    "verified": True,
                    "remaining_unrevoked_sessions": invalid_count,
                    "evidence_ref": "auth-session-revocation:test",
                },
            ):
                result = self.coordinator.run_session_revocation_stage(
                    owner_id=self.owner.user_id,
                    request_id=self.request["request_id"],
                )
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(
                    result["reason_code"], "auth_revocation_unverified",
                )
                stage = self.ledger.get_request(
                    owner_id=self.owner.user_id,
                    request_id=self.request["request_id"],
                )["stages"][0]
                self.assertEqual(stage["status"], "blocked")
                self.assertEqual(
                    stage["reason_code"], "auth_revocation_unverified",
                )
                # Use a fresh request for the next malformed numeric variant.
                if invalid_count is False:
                    self.request = self.ledger.create_request(
                        owner_id=self.owner.user_id,
                        idempotency_key="account-delete-numeric-receipt",
                        actor_id=self.owner.user_id,
                        policy_version="privacy-v1",
                    )

    def test_auth_adapter_error_is_preserved_when_ledger_cleanup_fails(self):
        original = RuntimeError("auth adapter failed")
        with patch.object(
            self.auth, "disable_and_revoke_sessions_for_erasure",
            side_effect=original,
        ), patch.object(
            self.ledger, "fail_stage",
            side_effect=RuntimeError("ledger cleanup failed"),
        ):
            with self.assertRaises(RuntimeError) as raised:
                self.coordinator.run_session_revocation_stage(
                    owner_id=self.owner.user_id,
                    request_id=self.request["request_id"],
                )
        self.assertIs(raised.exception, original)

    def test_active_work_fence_blocks_new_leases_and_waits_for_existing_lease(self):
        self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        conversation = store.create_conversation(owner_id=self.owner.user_id)
        cid = conversation["conversation_id"]
        store.acquire_generation_lease(
            owner_id=self.owner.user_id, conversation_id=cid,
            lease_token="existing-generation-lease", ttl_seconds=120,
        )
        peer_store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        coordinator = AccountErasureCoordinator(
            self.ledger, self.auth, worker_id="trusted-erasure-worker",
            conversation_store=store,
        )
        draining = coordinator.run_active_work_fence_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(draining["status"], "draining")
        self.assertEqual(draining["active_generation_leases"], 1)
        self.assertTrue(draining["new_work_blocked"])
        self.assertTrue(peer_store.is_owner_work_fenced(owner_id=self.owner.user_id))
        with self.assertRaises(ConversationConflict):
            peer_store.create_conversation(owner_id=self.owner.user_id)
        with self.assertRaises(ConversationConflict):
            peer_store.append_message(
                owner_id=self.owner.user_id, conversation_id=cid, role="user",
                content="must not be persisted", idempotency_key="late-message",
                expected_version=0,
            )
        with self.assertRaises(ConversationConflict):
            peer_store.archive_conversation(owner_id=self.owner.user_id, conversation_id=cid)
        with self.assertRaises(ConversationConflict):
            peer_store.acquire_generation_lease(
                owner_id=self.owner.user_id, conversation_id=cid,
                lease_token="new-generation-lease", ttl_seconds=120,
            )
        self.assertIsNone(peer_store.renew_generation_lease(
            owner_id=self.owner.user_id, conversation_id=cid,
            lease_token="existing-generation-lease", ttl_seconds=120,
        ))
        self.assertTrue(store.release_generation_lease(
            owner_id=self.owner.user_id, conversation_id=cid,
            lease_token="existing-generation-lease",
        ))
        completed = coordinator.run_active_work_fence_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(completed["status"], "completed")
        self.assertTrue(completed["new_work_blocked"])
        state = self.ledger.get_request(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(state["stages"][1]["status"], "completed")
        self.assertEqual(state["stages"][2]["status"], "pending")

    def test_conversations_stage_deletes_only_fenced_owner_data_and_is_idempotent(self):
        self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        first = store.create_conversation(owner_id=self.owner.user_id)
        second = store.create_conversation(owner_id=self.owner.user_id)
        foreign = store.create_conversation(owner_id="another-owner")
        store.append_message(
            owner_id=self.owner.user_id, conversation_id=first["conversation_id"],
            role="user", content="owner private message", idempotency_key="owner-message",
        )
        store.append_message(
            owner_id=self.owner.user_id, conversation_id=second["conversation_id"],
            role="user", content="second private message", idempotency_key="owner-message-2",
        )
        store.append_message(
            owner_id="another-owner", conversation_id=foreign["conversation_id"],
            role="user", content="foreign message", idempotency_key="foreign-message",
        )
        coordinator = AccountErasureCoordinator(
            self.ledger, self.auth, worker_id="trusted-erasure-worker",
            conversation_store=store,
        )
        fenced = coordinator.run_active_work_fence_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(fenced["status"], "completed")
        result = coordinator.run_conversations_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["conversations_deleted"], 2)
        self.assertEqual(result["messages_deleted"], 2)
        self.assertEqual(store.list_conversations(owner_id=self.owner.user_id), [])
        self.assertEqual(len(store.list_conversations(owner_id="another-owner")), 1)
        foreign_messages = store.list_messages(
            owner_id="another-owner", conversation_id=foreign["conversation_id"],
        )
        self.assertEqual(len(foreign_messages), 1)
        self.assertEqual(foreign_messages[0]["content"], "foreign message")
        replay = coordinator.run_conversations_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["evidence_ref"], result["evidence_ref"])
        state = self.ledger.get_request(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(state["stages"][2]["status"], "completed")
        self.assertEqual(state["stages"][3]["status"], "pending")

    def test_fence_and_bulk_delete_detect_lease_with_mismatched_owner_column(self):
        store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        conversation = store.create_conversation(owner_id=self.owner.user_id)
        store.acquire_generation_lease(
            owner_id=self.owner.user_id,
            conversation_id=conversation["conversation_id"],
            lease_token="integrity-mismatch-lease",
        )
        store.fence_owner_work(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        with store._connect() as db:
            db.execute(
                "UPDATE conversation_generation_leases SET owner_id=? WHERE conversation_id=?",
                ("another-owner", conversation["conversation_id"]),
            )
        fence = store.fence_owner_work(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(fence["active_generation_leases"], 1)
        with self.assertRaisesRegex(ConversationConflict, "owner_generation_work_not_drained"):
            store.delete_all_owner_conversations(
                owner_id=self.owner.user_id, request_id=self.request["request_id"],
            )
        self.assertIsNotNone(store.get_conversation(
            owner_id=self.owner.user_id, conversation_id=conversation["conversation_id"],
        ))


    def _memory_coordinator(self, store):
        class Keyring:
            def __init__(self):
                self.values = {}
            def get_password(self, service, account):
                return self.values.get((service, account))
            def delete_password(self, service, account):
                self.values.pop((service, account), None)

        import hashlib
        keyring = Keyring()
        digest = hashlib.sha256(self.owner.user_id.encode("utf-8")).hexdigest()
        keyring.values[("yuki-companion-memory", "owner-" + digest)] = "test-key"
        consent = MemoryConsentStore(Path(self.tempdir.name) / "memory-consent.json")
        consent.set_enabled(self.owner.user_id, True)
        memory = OwnerMemoryService(
            Path(self.tempdir.name) / "owner-memory", consent,
            keyring_module=keyring, work_fence_store=store,
        )
        return AccountErasureCoordinator(
            self.ledger, self.auth, worker_id="trusted-erasure-worker",
            conversation_store=store, owner_memory_service=memory,
        ), memory, consent, keyring, digest

    def _complete_prior_erasure_stages(self, store):
        self.coordinator.run_session_revocation_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.coordinator = AccountErasureCoordinator(
            self.ledger, self.auth, worker_id="trusted-erasure-worker",
            conversation_store=store,
        )
        self.coordinator.run_active_work_fence_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.coordinator.run_conversations_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )

    def test_memory_stage_requires_exact_durable_fence_and_prior_stages(self):
        store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        coordinator, _, _, _, _ = self._memory_coordinator(store)
        with self.assertRaises(ErasureConflict):
            coordinator.run_memory_stage(
                owner_id=self.owner.user_id, request_id=self.request["request_id"],
            )
        self.assertFalse(store.is_owner_work_fenced(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        ))

    @unittest.skipUnless(os.name == "posix", "secure descriptor-relative erasure adapter is POSIX-only")
    def test_memory_stage_erases_only_owner_and_persists_tombstone(self):
        store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        self._complete_prior_erasure_stages(store)
        coordinator, memory, consent, keyring, digest = self._memory_coordinator(store)
        namespace = memory.root / digest
        namespace.mkdir(mode=0o700)
        if hasattr(namespace, "chmod"):
            namespace.chmod(0o700)
        (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")
        other_digest = hashlib.sha256(b"other-owner").hexdigest()
        other_namespace = memory.root / other_digest
        other_namespace.mkdir(mode=0o700)
        (other_namespace / "memory.enc.json").write_text("foreign", encoding="utf-8")

        result = coordinator.run_memory_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["evidence_ref"].startswith("owner-memory-erasure:"))
        self.assertFalse(consent.is_enabled(self.owner.user_id))
        self.assertIsNone(keyring.get_password("yuki-companion-memory", "owner-" + digest))
        self.assertFalse(namespace.exists())
        self.assertTrue(other_namespace.exists())
        self.assertTrue(memory._is_erased(self.owner.user_id))
        with self.assertRaises(PermissionError):
            memory.store_for_owner(self.owner.user_id).add("late stale write")
        replay = coordinator.run_memory_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["evidence_ref"], result["evidence_ref"])

    def test_memory_stage_blocks_unknown_files_before_key_deletion(self):
        store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        self._complete_prior_erasure_stages(store)
        coordinator, memory, consent, keyring, digest = self._memory_coordinator(store)
        namespace = memory.root / digest
        namespace.mkdir(mode=0o700)
        if hasattr(namespace, "chmod"):
            namespace.chmod(0o700)
        (namespace / "unexpected.db").write_text("preserve", encoding="utf-8")
        result = coordinator.run_memory_stage(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(consent.is_enabled(self.owner.user_id))
        self.assertEqual(keyring.get_password("yuki-companion-memory", "owner-" + digest), "test-key")
        self.assertTrue((namespace / "unexpected.db").exists())

    def test_conversations_stage_cannot_run_before_prior_stages(self):
        store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        coordinator = AccountErasureCoordinator(
            self.ledger, self.auth, worker_id="trusted-erasure-worker",
            conversation_store=store,
        )
        with self.assertRaises(ErasureConflict):
            coordinator.run_conversations_stage(
                owner_id=self.owner.user_id, request_id=self.request["request_id"],
            )

    def test_active_work_fence_requires_conversation_store_adapter(self):
        with self.assertRaisesRegex(RuntimeError, "conversation_store_adapter_unavailable"):
            self.coordinator.run_active_work_fence_stage(
                owner_id=self.owner.user_id, request_id=self.request["request_id"],
            )

    def test_active_work_stage_cannot_be_claimed_before_session_revocation(self):
        with self.assertRaises(ErasureConflict):
            self.ledger.claim_stage(
                owner_id=self.owner.user_id, request_id=self.request["request_id"],
                stage_name=ERASURE_STAGES[1], worker_id="trusted-erasure-worker",
            )


    def test_artifact_stage_does_not_seal_inventory_before_prior_stages(self):
        from core.erasure_artifact_registry import ErasureArtifactRegistry

        store = ConversationStore(str(Path(self.tempdir.name) / "conversations.sqlite3"))
        store.fence_owner_work(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
        )
        registry = ErasureArtifactRegistry(
            Path(self.tempdir.name) / "artifacts.sqlite3",
            work_fence_store=store,
            inventory_verifier=lambda *_args: True,
            deletion_receipt_verifier=lambda *_args: True,
            destination_fence_verifier=lambda *_args: True,
            destination_fence_status_verifier=lambda *_args: True,
        )
        coordinator = AccountErasureCoordinator(
            self.ledger, self.auth, worker_id="trusted-erasure-worker",
            conversation_store=store, artifact_registry=registry,
        )

        # Session revocation is still pending, so the ledger must reject the
        # exports stage before the registry can irreversibly seal its category.
        with self.assertRaises(ErasureConflict):
            coordinator.run_exports_stage(
                owner_id=self.owner.user_id, request_id=self.request["request_id"],
            )
        summary = registry.summary(
            owner_id=self.owner.user_id, request_id=self.request["request_id"],
            categories={"export"},
        )
        self.assertEqual(summary["sealed_categories"], [])
        self.assertEqual(
            self.ledger.get_request(
                owner_id=self.owner.user_id, request_id=self.request["request_id"],
            )["stages"][9]["status"],
            "pending",
        )



if __name__ == "__main__":
    unittest.main()
