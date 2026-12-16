import hashlib
import hmac
import tempfile
import unittest
from pathlib import Path

from core.conversation_store import ConversationStore
from core.oauth_credential_vault import OAuthCredentialError, SQLiteOAuthCredentialVault


class TestOnlyCipher:
    """Test-only authenticated transform; never use outside this test module."""

    def __init__(self):
        self.key = b"test-only-key-material-for-vault-tests"

    def _mask(self, associated_data, counter):
        return hmac.new(self.key, associated_data + b"\\0" + counter.to_bytes(4, "big"), hashlib.sha256).digest()

    def encrypt(self, plaintext, *, associated_data):
        ciphertext = bytearray()
        for counter, offset in enumerate(range(0, len(plaintext), 32)):
            mask = self._mask(associated_data, counter)
            ciphertext.extend(a ^ b for a, b in zip(plaintext[offset:offset + 32], mask))
        ciphertext = bytes(ciphertext)
        tag = hmac.new(self.key, associated_data + b"\\0" + ciphertext, hashlib.sha256).digest()
        return "test-key-v1", tag + ciphertext

    def decrypt(self, key_id, ciphertext, *, associated_data):
        if key_id != "test-key-v1" or len(ciphertext) < 32:
            raise ValueError("invalid test ciphertext")
        tag, encrypted = ciphertext[:32], ciphertext[32:]
        expected = hmac.new(self.key, associated_data + b"\\0" + encrypted, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError("authentication failed")
        plaintext = bytearray()
        for counter, offset in enumerate(range(0, len(encrypted), 32)):
            mask = self._mask(associated_data, counter)
            plaintext.extend(a ^ b for a, b in zip(encrypted[offset:offset + 32], mask))
        return bytes(plaintext)


class OAuthCredentialVaultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "credentials.sqlite3")
        self.cipher = TestOnlyCipher()
        self.fence = ConversationStore(str(Path(self.tmp.name) / "conversations.sqlite3"))
        self.vault = SQLiteOAuthCredentialVault(
            self.path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )
        self.vault.bind_owner_work_fence_store(self.fence)

    def store(self, owner="owner-a", account="acct-1"):
        return self.vault.store(
            owner_id=owner, provider_id="upwork", account_id=account,
            access_token="access.token-1", refresh_token="refresh.token-1",
            expires_at=2000, scopes=["profile:read", "jobs:read"],
        )

    def test_persists_encrypted_tokens_and_round_trips_after_restart(self):
        self.store()
        raw = Path(self.path).read_bytes()
        self.assertNotIn(b"access.token-1", raw)
        self.assertNotIn(b"refresh.token-1", raw)
        restarted = SQLiteOAuthCredentialVault(
            self.path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )
        record = restarted.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual(record.access_token, "access.token-1")
        self.assertEqual(record.refresh_token, "refresh.token-1")
        self.assertEqual(record.version, 1)
        self.assertNotIn("access.token-1", repr(record))

    def test_owner_and_account_isolation(self):
        self.store()
        self.assertIsNone(self.vault.get(owner_id="owner-b", provider_id="upwork", account_id="acct-1"))
        self.assertIsNone(self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="other"))
        self.vault.store(owner_id="owner-b", provider_id="upwork", account_id="acct-1",
                         access_token="other.access", refresh_token=None, expires_at=2000, scopes=[])
        self.assertEqual(len(self.vault.list_accounts(owner_id="owner-a")), 1)
        self.assertEqual(len(self.vault.list_accounts(owner_id="owner-b")), 1)

    def test_duplicate_store_rejected(self):
        self.store()
        with self.assertRaisesRegex(OAuthCredentialError, "credential_already_exists"):
            self.store()

    def test_refresh_rotation_is_compare_and_swap_and_one_time(self):
        self.store()
        version = self.vault.rotate(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=1, expected_refresh_token="refresh.token-1",
            access_token="access.token-2", refresh_token="refresh.token-2",
            expires_at=3000, scopes=["jobs:read"],
        )
        self.assertEqual(version, 2)
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual((record.access_token, record.refresh_token, record.scopes),
                         ("access.token-2", "refresh.token-2", ("jobs:read",)))
        with self.assertRaisesRegex(OAuthCredentialError, "stale_refresh_generation"):
            self.vault.rotate(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                expected_version=1, expected_refresh_token="refresh.token-1",
                access_token="access.token-3", refresh_token="refresh.token-3",
                expires_at=3000, scopes=["jobs:read"],
            )

    def test_refresh_token_is_retained_when_rotation_response_omits_it(self):
        self.store()
        self.vault.rotate(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=1, expected_refresh_token="refresh.token-1",
            access_token="access.token-2", refresh_token=None,
            expires_at=3000, scopes=["jobs:read"],
        )
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual(record.refresh_token, "refresh.token-1")
        self.vault.rotate(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=2, expected_refresh_token="refresh.token-1",
            access_token="access.token-3", refresh_token="refresh.token-3",
            expires_at=4000, scopes=["jobs:read"],
        )

    def test_refresh_rotation_rejects_wrong_token(self):
        self.store()
        with self.assertRaisesRegex(OAuthCredentialError, "stale_refresh_generation"):
            self.vault.rotate(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                expected_version=1, expected_refresh_token="wrong.refresh",
                access_token="access.token-2", refresh_token="refresh.token-2",
                expires_at=3000, scopes=[],
            )

    def test_aead_associated_data_prevents_cross_account_ciphertext_swap(self):
        self.store(account="acct-1")
        self.vault.store(owner_id="owner-a", provider_id="upwork", account_id="acct-2",
                         access_token="second.access", refresh_token=None, expires_at=2000, scopes=[])
        with self.vault._connect() as db:
            first = db.execute("SELECT access_ciphertext FROM oauth_credentials WHERE account_id='acct-1'").fetchone()[0]
            db.execute("UPDATE oauth_credentials SET access_ciphertext=? WHERE account_id='acct-2'", (first,))
        with self.assertRaisesRegex(OAuthCredentialError, "access_token_decryption_failed"):
            self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-2")

    def test_delete_owner_erases_only_local_credentials_for_that_owner(self):
        self.store(owner="owner-a", account="acct-1")
        self.store(owner="owner-a", account="acct-2")
        self.store(owner="owner-b", account="acct-1")

        self.vault.begin_owner_erasure(owner_id="owner-a", request_id="erase-a")
        with self.assertRaises(ValueError):
            self.vault.complete_owner_erasure(owner_id="owner-a", request_id="erase-a")
        self.assertEqual(self.vault.delete_owner(owner_id="owner-a", request_id="erase-a"), 2)
        self.assertEqual(self.vault.list_accounts(owner_id="owner-a"), [])
        self.assertEqual(len(self.vault.list_accounts(owner_id="owner-b")), 1)
        self.assertEqual(self.vault.delete_owner(owner_id="owner-a", request_id="erase-a"), 0)
        self.vault.complete_owner_erasure(owner_id="owner-a", request_id="erase-a")

    def test_delete_owner_rolls_back_when_sqlite_rejects_deletion(self):
        self.store(owner="owner-a", account="acct-1")
        self.store(owner="owner-a", account="acct-2")
        self.store(owner="owner-b", account="acct-1")
        with self.vault._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_owner_a_erasure
                BEFORE DELETE ON oauth_credentials
                WHEN OLD.owner_id = 'owner-a'
                BEGIN
                    SELECT RAISE(ABORT, 'simulated erasure failure');
                END
            """)

        self.vault.begin_owner_erasure(owner_id="owner-a", request_id="erase-a")
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.vault.delete_owner(owner_id="owner-a", request_id="erase-a")

        self.assertEqual(len(self.vault.list_accounts(owner_id="owner-a")), 2)
        self.assertEqual(len(self.vault.list_accounts(owner_id="owner-b")), 1)

    def test_owner_erasure_fence_blocks_store_and_refresh_rotation(self):
        self.store()
        self.vault.begin_owner_erasure(owner_id="owner-a", request_id="erase-a")
        with self.assertRaises(PermissionError):
            self.store(account="acct-2")
        with self.assertRaises(PermissionError):
            self.vault.rotate(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                expected_version=1, expected_refresh_token="refresh.token-1",
                access_token="access.token-2", refresh_token="refresh.token-2",
                expires_at=3000, scopes=["jobs:read"],
            )
        # Reads remain available to the trusted revocation adapter until
        # remote provider revocation has been confirmed.
        self.assertEqual(
            self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1").refresh_token,
            "refresh.token-1",
        )
        with self.assertRaises(ValueError):
            self.vault.complete_owner_erasure(owner_id="owner-a", request_id="erase-a")
        self.vault.delete_owner(owner_id="owner-a", request_id="erase-a")
        self.vault.complete_owner_erasure(owner_id="owner-a", request_id="erase-a")
        with self.assertRaises(PermissionError):
            self.store(account="acct-3")

    def test_writes_fail_closed_until_shared_owner_fence_is_bound(self):
        unbound = SQLiteOAuthCredentialVault(
            str(Path(self.tmp.name) / "unbound.sqlite3"),
            cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000,
        )
        with self.assertRaisesRegex(RuntimeError, "owner_work_fence_store_not_bound"):
            unbound.store(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                access_token="access.token-1", refresh_token="refresh.token-1",
                expires_at=2000, scopes=["profile:read"],
            )

    def test_disconnect_deletes_credentials_and_is_idempotent(self):
        self.store()
        self.assertTrue(self.vault.disconnect(owner_id="owner-a", provider_id="upwork", account_id="acct-1"))
        self.assertFalse(self.vault.disconnect(owner_id="owner-a", provider_id="upwork", account_id="acct-1"))
        self.assertIsNone(self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1"))

    def test_version_fenced_disconnect_cannot_delete_a_newer_credential(self):
        self.store()
        self.assertFalse(self.vault.disconnect(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=2,
        ))
        self.assertEqual(self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ).version, 1)
        self.assertTrue(self.vault.disconnect(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=1,
        ))

    def test_rejects_expired_tokens_and_invalid_scopes(self):
        with self.assertRaisesRegex(OAuthCredentialError, "invalid_token_expiry"):
            self.vault.store(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                             access_token="access.token", refresh_token=None, expires_at=1000, scopes=[])
        with self.assertRaisesRegex(OAuthCredentialError, "invalid_scopes"):
            self.vault.store(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                             access_token="access.token", refresh_token=None, expires_at=2000, scopes=["bad scope"])

    def test_corrupt_or_tampered_ciphertext_fails_closed(self):
        self.store()
        with self.vault._connect() as db:
            db.execute("UPDATE oauth_credentials SET access_ciphertext=? WHERE account_id='acct-1'", (b"tampered",))
        with self.assertRaisesRegex(OAuthCredentialError, "access_token_decryption_failed"):
            self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")


    def test_owner_key_inventory_survives_credential_deletion_and_requires_scoped_provider(self):
        self.store(owner="owner-a", account="acct-1")
        self.store(owner="owner-b", account="acct-1")
        self.fence.fence_owner_work(owner_id="owner-a", request_id="erase-a")
        self.vault.begin_owner_erasure(owner_id="owner-a", request_id="erase-a")
        self.assertEqual(
            self.vault.capture_owner_key_references(owner_id="owner-a", request_id="erase-a"),
            1,
        )
        self.vault.delete_owner(owner_id="owner-a", request_id="erase-a")
        self.vault.complete_owner_erasure(owner_id="owner-a", request_id="erase-a")

        with self.assertRaisesRegex(OAuthCredentialError, "owner_scoped_key_destruction_unavailable"):
            self.vault.destroy_owner_key_references(owner_id="owner-a", request_id="erase-a")
        self.assertEqual(len(self.vault.list_accounts(owner_id="owner-b")), 1)

    def test_shared_or_unverified_key_is_never_destroyed(self):
        class SharedCipher(TestOnlyCipher):
            def __init__(self):
                super().__init__()
                self.destroy_calls = 0

            def is_owner_scoped_key(self, owner_id, key_id):
                return False

            def destroy_owner_key(self, owner_id, key_id, request_id):
                self.destroy_calls += 1
                return True

            def is_owner_key_destroyed(self, owner_id, key_id, request_id):
                return True

        self.store()
        cipher = SharedCipher()
        vault = SQLiteOAuthCredentialVault(
            self.path, cipher=cipher, hmac_key=b"h" * 32, clock=lambda: 1000,
        )
        vault.bind_owner_work_fence_store(self.fence)
        self.fence.fence_owner_work(owner_id="owner-a", request_id="erase-a")
        vault.begin_owner_erasure(owner_id="owner-a", request_id="erase-a")
        vault.capture_owner_key_references(owner_id="owner-a", request_id="erase-a")
        vault.delete_owner(owner_id="owner-a", request_id="erase-a")
        vault.complete_owner_erasure(owner_id="owner-a", request_id="erase-a")
        with self.assertRaisesRegex(OAuthCredentialError, "encryption_key_is_shared_or_scope_unverified"):
            vault.destroy_owner_key_references(owner_id="owner-a", request_id="erase-a")
        self.assertEqual(cipher.destroy_calls, 0)

    def test_owner_key_destruction_requires_provider_confirmation(self):
        class ScopedCipher(TestOnlyCipher):
            def __init__(self):
                super().__init__()
                self.destroyed = set()
                self.calls = []

            def is_owner_scoped_key(self, owner_id, key_id):
                return owner_id == "owner-a" and key_id == "test-key-v1"

            def destroy_owner_key(self, owner_id, key_id, request_id):
                self.calls.append((owner_id, key_id, request_id))
                self.destroyed.add((owner_id, key_id, request_id))
                return True

            def is_owner_key_destroyed(self, owner_id, key_id, request_id):
                return (owner_id, key_id, request_id) in self.destroyed

        self.store()
        cipher = ScopedCipher()
        # Existing ciphertext is test-only; the captured key ID is the cipher's
        # declared key identifier and the provider API receives the owner scope.
        vault = SQLiteOAuthCredentialVault(
            self.path, cipher=cipher, hmac_key=b"h" * 32, clock=lambda: 1000,
        )
        vault.bind_owner_work_fence_store(self.fence)
        self.fence.fence_owner_work(owner_id="owner-a", request_id="erase-a")
        vault.begin_owner_erasure(owner_id="owner-a", request_id="erase-a")
        vault.capture_owner_key_references(owner_id="owner-a", request_id="erase-a")
        vault.delete_owner(owner_id="owner-a", request_id="erase-a")
        vault.complete_owner_erasure(owner_id="owner-a", request_id="erase-a")
        result = vault.destroy_owner_key_references(owner_id="owner-a", request_id="erase-a")
        self.assertEqual(result, {"verified": True, "keys_destroyed": 1, "keys_remaining": 0})
        self.assertEqual(cipher.calls, [("owner-a", "test-key-v1", "erase-a")])



if __name__ == "__main__":
    unittest.main()
