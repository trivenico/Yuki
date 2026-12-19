from __future__ import annotations

import hashlib
import hmac
import tempfile
import unittest
from threading import Event, Thread
from pathlib import Path
from unittest.mock import patch

from core.conversation_store import ConversationStore
from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import AccountErasureLedger, ERASURE_STAGES
from core.auth import BuiltInAuthService
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_credential_vault import SQLiteOAuthCredentialVault
from core.oauth_erasure_service import OAuthErasureError, OAuthErasureService


class TestOnlyCipher:
    """Test-only authenticated transform; never use outside this test module."""

    def __init__(self):
        self.key = b"test-only-key-material-for-oauth-erasure-tests"

    def _mask(self, associated_data, counter):
        return hmac.new(
            self.key, associated_data + b"\x00" + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()

    def encrypt(self, plaintext, *, associated_data):
        ciphertext = bytearray()
        for counter, offset in enumerate(range(0, len(plaintext), 32)):
            mask = self._mask(associated_data, counter)
            ciphertext.extend(a ^ b for a, b in zip(plaintext[offset:offset + 32], mask))
        encrypted = bytes(ciphertext)
        tag = hmac.new(self.key, associated_data + b"\x00" + encrypted, hashlib.sha256).digest()
        return "test-key-v1", tag + encrypted

    def decrypt(self, key_id, ciphertext, *, associated_data):
        if key_id != "test-key-v1" or len(ciphertext) < 32:
            raise ValueError("invalid test ciphertext")
        tag, encrypted = ciphertext[:32], ciphertext[32:]
        expected = hmac.new(self.key, associated_data + b"\x00" + encrypted, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError("authentication failed")
        plaintext = bytearray()
        for counter, offset in enumerate(range(0, len(encrypted), 32)):
            mask = self._mask(associated_data, counter)
            plaintext.extend(a ^ b for a, b in zip(encrypted[offset:offset + 32], mask))
        return bytes(plaintext)


class OAuthErasureServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.owner = "owner-a"
        self.other = "owner-b"
        self.request_id = "oauth-erasure-request-a"
        self.registry = SQLiteOAuthConnectionRegistry(
            str(root / "connections.sqlite3"), clock=lambda: 1000,
        )
        self.vault = SQLiteOAuthCredentialVault(
            str(root / "credentials.sqlite3"), cipher=TestOnlyCipher(),
            hmac_key=b"h" * 32, clock=lambda: 1000,
        )
        self.fence = ConversationStore(str(root / "conversations.sqlite3"))
        self.registry.bind_owner_work_fence_store(self.fence)
        self.vault.bind_owner_work_fence_store(self.fence)
        self.revocations = []

    def _fence(self):
        self.fence.fence_owner_work(owner_id=self.owner, request_id=self.request_id)

    def _store_account(self, owner="owner-a", account="account-a", *, metadata=True, credential=True):
        if metadata:
            self.registry.register(
                owner_id=owner, provider_id="provider-a", account_id=account,
                scopes=("profile:read",),
            )
        if credential:
            self.vault.store(
                owner_id=owner, provider_id="provider-a", account_id=account,
                access_token="access.token.secret", refresh_token="refresh.token.secret",
                expires_at=2000, scopes=("profile:read",),
            )

    def _revoker(self, credential):
        # Tokens must still be present while the provider revocation callback runs.
        stored = self.vault.get(
            owner_id=credential.owner_id, provider_id=credential.provider_id,
            account_id=credential.account_id,
        )
        self.assertIsNotNone(stored)
        self.assertEqual(stored.refresh_token, credential.refresh_token)
        self.revocations.append((credential.provider_id, credential.account_id, credential.version))
        return {
            "status": "revoked",
            "receipt_ref": "oauth-revocation:receipt-123",
        }

    def _service(self, revoker=None):
        return OAuthErasureService(
            self.registry, self.vault, work_fence_store=self.fence, revoker=revoker,
        )

    def test_remote_revocation_precedes_local_deletion_and_owner_isolation(self):
        self._store_account()
        self._store_account(owner=self.other, account="account-b")
        service = self._service(self._revoker)
        with self.assertRaisesRegex(OAuthErasureError, "matching_owner_work_fence_required"):
            service.erase_owner(self.owner, request_id=self.request_id)
        self._fence()

        result = service.erase_owner(self.owner, request_id=self.request_id)
        self.assertTrue(result["verified"])
        self.assertTrue(result["owner_tombstones_persisted"])
        self.assertEqual(result["remote_revocations_confirmed"], 1)
        self.assertEqual(result["credential_rows_deleted"], 1)
        self.assertEqual(result["connection_rows_deleted"], 1)
        self.assertTrue(result["evidence_ref"].startswith("oauth-erasure:"))
        self.assertEqual(len(self.revocations), 1)
        self.assertEqual(self.registry.list_for_owner(owner_id=self.owner), [])
        self.assertEqual(self.vault.list_accounts(owner_id=self.owner), [])
        self.assertEqual(len(self.registry.list_for_owner(owner_id=self.other)), 1)
        self.assertEqual(len(self.vault.list_accounts(owner_id=self.other)), 1)
        self.assertEqual(self.registry.owner_erasure_state(owner_id=self.owner)[1], "completed")
        self.assertEqual(self.vault.owner_erasure_state(owner_id=self.owner)[1], "completed")

        replay = service.erase_owner(self.owner, request_id=self.request_id)
        self.assertEqual(replay["evidence_ref"], result["evidence_ref"])
        self.assertEqual(replay["remote_revocations_confirmed"], 1)
        self.assertEqual(len(self.revocations), 1)

    def test_shared_work_fence_blocks_all_oauth_mutations(self):
        self._store_account()
        self._fence()
        self._service(self._revoker)  # binds both stores to this exact ConversationStore
        with self.assertRaisesRegex(PermissionError, "owner_work_fenced"):
            self.registry.register(
                owner_id=self.owner, provider_id="provider-a", account_id="new-account",
                scopes=("profile:read",),
            )
        with self.assertRaisesRegex(PermissionError, "owner_work_fenced"):
            self.registry.remove(
                owner_id=self.owner, provider_id="provider-a", account_id="account-a",
            )
        with self.assertRaisesRegex(PermissionError, "owner_work_fenced"):
            self.vault.store(
                owner_id=self.owner, provider_id="provider-a", account_id="new-account",
                access_token="new.access.token", refresh_token=None,
                expires_at=2000, scopes=("profile:read",),
            )
        with self.assertRaisesRegex(PermissionError, "owner_work_fenced"):
            self.vault.rotate(
                owner_id=self.owner, provider_id="provider-a", account_id="account-a",
                expected_version=1, expected_refresh_token="refresh.token.secret",
                access_token="access.token.next", refresh_token="refresh.token.next",
                expires_at=2500, scopes=("profile:read",),
            )
        with self.assertRaisesRegex(PermissionError, "owner_work_fenced"):
            self.vault.disconnect(
                owner_id=self.owner, provider_id="provider-a", account_id="account-a",
            )
        self.assertEqual(len(self.registry.list_for_owner(owner_id=self.owner)), 1)
        self.assertEqual(len(self.vault.list_accounts(owner_id=self.owner)), 1)

    def test_missing_provider_adapter_keeps_tokens_and_connection_metadata(self):
        self._store_account()
        self._fence()
        service = self._service()
        with self.assertRaisesRegex(OAuthErasureError, "oauth_revocation_adapter_unavailable"):
            service.erase_owner(self.owner, request_id=self.request_id)
        self.assertIsNotNone(self.vault.get(
            owner_id=self.owner, provider_id="provider-a", account_id="account-a",
        ))
        self.assertEqual(len(self.registry.list_for_owner(owner_id=self.owner)), 1)
        self.assertEqual(self.registry.owner_erasure_state(owner_id=self.owner)[1], "in_progress")
        self.assertEqual(self.vault.owner_erasure_state(owner_id=self.owner)[1], "in_progress")
        with self.assertRaises(PermissionError):
            self._store_account(account="new-account")

    def test_tombstone_failure_does_not_retain_adapter_exception(self):
        self._fence()
        with patch.object(
            self.registry, "begin_owner_erasure",
            side_effect=RuntimeError("private tombstone backend detail"),
        ):
            with self.assertRaisesRegex(OAuthErasureError, "oauth_erasure_tombstone_persistence_failed") as raised:
                self._service(self._revoker).erase_owner(self.owner, request_id=self.request_id)
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)

    def test_key_inventory_failure_does_not_retain_adapter_exception(self):
        self._fence()
        with patch.object(
            self.vault, "capture_owner_key_references",
            side_effect=RuntimeError("private key inventory detail"),
        ):
            with self.assertRaisesRegex(OAuthErasureError, "oauth_key_inventory_capture_failed") as raised:
                self._service(self._revoker).erase_owner(self.owner, request_id=self.request_id)
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)

    def test_revocation_journal_failure_does_not_retain_adapter_exception(self):
        self._store_account()
        self._fence()
        with patch.object(
            self.registry, "get_erasure_attempt",
            side_effect=ValueError("private journal backend detail"),
        ):
            with self.assertRaisesRegex(OAuthErasureError, "oauth_revocation_journal_conflict") as raised:
                self._service(self._revoker).erase_owner(self.owner, request_id=self.request_id)
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)

    def test_work_fence_exception_is_redacted_without_retaining_context(self):
        self._store_account()
        service = self._service(self._revoker)
        with patch.object(
            self.fence, "is_owner_work_fenced",
            side_effect=RuntimeError("private-owner-identifier fence backend detail"),
        ):
            with self.assertRaisesRegex(OAuthErasureError, "oauth_owner_work_fence_unavailable") as raised:
                service.erase_owner(self.owner, request_id=self.request_id)
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)
        self.assertNotIn("private-owner-identifier", str(raised.exception))

    def test_ambiguous_remote_outcome_is_journaled_and_never_retried(self):
        self._store_account()
        self._fence()
        calls = []

        def ambiguous(_credential):
            calls.append("attempt")
            raise TimeoutError("provider response lost")

        with self.assertRaisesRegex(OAuthErasureError, "oauth_remote_revocation_ambiguous") as raised:
            self._service(ambiguous).erase_owner(self.owner, request_id=self.request_id)
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)
        with self.assertRaisesRegex(OAuthErasureError, "oauth_remote_revocation_requires_operator_review"):
            self._service(self._revoker).erase_owner(self.owner, request_id=self.request_id)
        self.assertEqual(calls, ["attempt"])
        self.assertEqual(self.revocations, [])
        self.assertEqual(len(self.registry.list_for_owner(owner_id=self.owner)), 1)
        self.assertEqual(len(self.vault.list_accounts(owner_id=self.owner)), 1)

    def test_confirmed_remote_revocation_survives_crash_during_local_cleanup(self):
        self._store_account()
        self._fence()
        service = self._service(self._revoker)
        with patch.object(self.registry, "delete_owner", side_effect=RuntimeError("injected local delete failure")):
            with self.assertRaisesRegex(RuntimeError, "injected local delete failure"):
                service.erase_owner(self.owner, request_id=self.request_id)
        self.assertEqual(self.vault.list_accounts(owner_id=self.owner), [])
        self.assertEqual(len(self.registry.list_for_owner(owner_id=self.owner)), 1)
        self.assertEqual(len(self.revocations), 1)

        result = service.erase_owner(self.owner, request_id=self.request_id)
        self.assertTrue(result["verified"])
        self.assertEqual(result["remote_revocations_confirmed"], 1)
        self.assertEqual(self.registry.list_for_owner(owner_id=self.owner), [])
        self.assertEqual(len(self.revocations), 1)

    def test_confirmed_revocation_recovers_after_store_reconstruction(self):
        self._store_account()
        self._fence()
        first_service = self._service(self._revoker)
        with patch.object(
            self.registry, "delete_owner",
            side_effect=RuntimeError("simulated process interruption"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated process interruption"):
                first_service.erase_owner(self.owner, request_id=self.request_id)

        # Recreate every persistence adapter as a fresh process would after restart.
        root = Path(self.temp.name)
        restarted_registry = SQLiteOAuthConnectionRegistry(
            str(root / "connections.sqlite3"), clock=lambda: 1000,
        )
        restarted_vault = SQLiteOAuthCredentialVault(
            str(root / "credentials.sqlite3"), cipher=TestOnlyCipher(),
            hmac_key=b"h" * 32, clock=lambda: 1000,
        )
        restarted_fence = ConversationStore(str(root / "conversations.sqlite3"))
        restarted_service = OAuthErasureService(
            restarted_registry, restarted_vault,
            work_fence_store=restarted_fence, revoker=self._revoker,
        )

        result = restarted_service.erase_owner(
            self.owner, request_id=self.request_id,
        )
        self.assertTrue(result["verified"])
        self.assertEqual(result["remote_revocations_confirmed"], 1)
        self.assertEqual(self.revocations, [("provider-a", "account-a", 1)])
        self.assertEqual(restarted_registry.list_for_owner(owner_id=self.owner), [])
        self.assertEqual(restarted_vault.list_accounts(owner_id=self.owner), [])
        self.assertEqual(
            restarted_registry.owner_erasure_state(owner_id=self.owner)[1],
            "completed",
        )
        self.assertEqual(
            restarted_vault.owner_erasure_state(owner_id=self.owner)[1],
            "completed",
        )

    def test_receipt_containing_a_secret_is_not_accepted_as_revocation_evidence(self):
        self._store_account()
        self._fence()

        def leaks_token(credential):
            return {
                "status": "revoked",
                "receipt_ref": "oauth-revocation:" + credential.access_token,
            }

        with self.assertRaisesRegex(OAuthErasureError, "oauth_remote_revocation_not_confirmed"):
            self._service(leaks_token).erase_owner(
                self.owner, request_id=self.request_id,
            )
        self.assertEqual(len(self.registry.list_for_owner(owner_id=self.owner)), 1)
        self.assertEqual(len(self.vault.list_accounts(owner_id=self.owner)), 1)

    def test_connection_without_local_credential_blocks_before_deletion(self):
        self._store_account(credential=False)
        self._fence()
        with self.assertRaisesRegex(OAuthErasureError, "oauth_credential_missing_for_remote_revocation"):
            self._service(self._revoker).erase_owner(self.owner, request_id=self.request_id)
        self.assertEqual(len(self.registry.list_for_owner(owner_id=self.owner)), 1)

    def test_credential_without_connection_metadata_is_still_revoked(self):
        self._store_account(metadata=False)
        self._fence()
        result = self._service(self._revoker).erase_owner(
            self.owner, request_id=self.request_id,
        )
        self.assertTrue(result["verified"])
        self.assertEqual(result["credential_rows_deleted"], 1)
        self.assertEqual(result["connection_rows_deleted"], 0)
        self.assertEqual(len(self.revocations), 1)

    def test_account_erasure_coordinator_completes_credentials_stage_with_receipt_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(
                str(root / "auth.sqlite3"), password_iterations=100_000,
                session_ttl_seconds=3600, max_failed_logins=3, lockout_seconds=30,
            )
            owner = auth.create_account(
                "oauth.erasure.owner", "A sufficiently long password 8!",
            )
            ledger = AccountErasureLedger(root / "erasure.sqlite3")
            request = ledger.create_request(
                owner_id=owner.user_id, idempotency_key="oauth-erasure-stage",
                actor_id=owner.user_id, policy_version="privacy-v1",
            )
            conversations = ConversationStore(str(root / "fence.sqlite3"))
            registry = SQLiteOAuthConnectionRegistry(str(root / "connections.sqlite3"))
            vault = SQLiteOAuthCredentialVault(
                str(root / "credentials.sqlite3"), cipher=TestOnlyCipher(),
                hmac_key=b"h" * 32, clock=lambda: 1000,
            )
            registry.bind_owner_work_fence_store(conversations)
            vault.bind_owner_work_fence_store(conversations)
            # Seed pre-erasure credentials while owner writes are still admitted.
            # Once the durable fence is committed, even fixture setup must be denied.
            registry.register(
                owner_id=owner.user_id, provider_id="provider-a",
                account_id="account-a", scopes=("profile:read",),
            )
            vault.store(
                owner_id=owner.user_id, provider_id="provider-a", account_id="account-a",
                access_token="access.token.secret", refresh_token="refresh.token.secret",
                expires_at=2000, scopes=("profile:read",),
            )
            conversations.fence_owner_work(
                owner_id=owner.user_id, request_id=request["request_id"],
            )
            for stage_name in ERASURE_STAGES[:6]:
                claim = ledger.claim_stage(
                    owner_id=owner.user_id, request_id=request["request_id"],
                    stage_name=stage_name, worker_id="trusted-erasure-worker",
                )
                ledger.complete_stage(
                    owner_id=owner.user_id, request_id=request["request_id"],
                    stage_name=stage_name, worker_id="trusted-erasure-worker",
                    lease_token=claim["lease_token"], adapter_version="test-prior-stage-v1",
                    evidence_ref="test-prior-stage:" + stage_name,
                )
            service = OAuthErasureService(
                registry, vault, work_fence_store=conversations,
                revoker=lambda _credential: {
                    "status": "revoked", "receipt_ref": "oauth-revocation:receipt-xyz",
                },
            )
            coordinator = AccountErasureCoordinator(
                ledger, auth, worker_id="trusted-erasure-worker",
                conversation_store=conversations, oauth_erasure_service=service,
            )
            result = coordinator.run_credentials_stage(
                owner_id=owner.user_id, request_id=request["request_id"],
            )
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["remote_revocations_confirmed"], 1)
            self.assertTrue(result["evidence_ref"].startswith("oauth-erasure:"))
            stage = ledger.get_request(
                owner_id=owner.user_id, request_id=request["request_id"],
            )["stages"][6]
            self.assertEqual(stage["status"], "completed")
            self.assertEqual(stage["adapter_version"], "oauth-credential-erasure-v1")

    def test_owner_write_guard_serializes_inflight_write_against_erasure_fence(self):
        entered = Event()
        release = Event()
        fence_finished = Event()
        failures = []

        def writer():
            try:
                with self.fence.owner_work_write_guard(owner_id=self.owner):
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("test_writer_release_timeout")
            except Exception as exc:
                failures.append(exc)

        def fence():
            try:
                self.fence.fence_owner_work(
                    owner_id=self.owner, request_id=self.request_id,
                )
                fence_finished.set()
            except Exception as exc:
                failures.append(exc)

        writer_thread = Thread(target=writer, daemon=True)
        writer_thread.start()
        self.assertTrue(entered.wait(2), "writer did not acquire owner guard")
        fence_thread = Thread(target=fence, daemon=True)
        fence_thread.start()
        self.assertFalse(
            fence_finished.wait(0.1),
            "erasure fence must wait for the already-guarded write",
        )
        release.set()
        writer_thread.join(3)
        fence_thread.join(3)
        self.assertFalse(writer_thread.is_alive())
        self.assertFalse(fence_thread.is_alive())
        self.assertEqual(failures, [])
        self.assertTrue(fence_finished.is_set())
        self.assertTrue(self.fence.is_owner_work_fenced(owner_id=self.owner))

    def test_durable_work_fence_blocks_oauth_writes_before_local_tombstones(self):
        service = self._service(self._revoker)
        self._fence()

        with self.assertRaisesRegex(PermissionError, "owner_work_fenced"):
            self.registry.register(
                owner_id=self.owner, provider_id="provider-a", account_id="new-metadata",
                scopes=("profile:read",),
            )
        with self.assertRaisesRegex(PermissionError, "owner_work_fenced"):
            self.vault.store(
                owner_id=self.owner, provider_id="provider-a", account_id="new-token",
                access_token="new.access.token", refresh_token=None,
                expires_at=2000, scopes=("profile:read",),
            )

        # The shared work fence protects the crash window before the two
        # independent SQLite stores have each persisted their own tombstone.
        self.assertIsNone(self.registry.owner_erasure_state(owner_id=self.owner))
        self.assertIsNone(self.vault.owner_erasure_state(owner_id=self.owner))

    def test_owner_erasure_tombstones_block_reconnection_and_new_tokens(self):
        self._store_account()
        self._fence()
        self._service(self._revoker).erase_owner(self.owner, request_id=self.request_id)
        with self.assertRaises(PermissionError):
            self.registry.register(
                owner_id=self.owner, provider_id="provider-a", account_id="new",
                scopes=("profile:read",),
            )
        with self.assertRaises(PermissionError):
            self.vault.store(
                owner_id=self.owner, provider_id="provider-a", account_id="new",
                access_token="new.access.token", refresh_token=None,
                expires_at=2000, scopes=("profile:read",),
            )


if __name__ == "__main__":
    unittest.main()
