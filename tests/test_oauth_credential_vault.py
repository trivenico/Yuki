import hashlib
import hmac
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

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
        self.vault = SQLiteOAuthCredentialVault(
            self.path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )

    def store(self, owner="owner-a", account="acct-1"):
        return self.vault.store(
            owner_id=owner, provider_id="upwork", account_id=account,
            access_token="access.token-1", refresh_token="refresh.token-1",
            expires_at=2000, scopes=["profile:read", "jobs:read"],
        )

    def test_legacy_schema_migrates_refresh_state_and_generation(self):
        legacy_path = str(Path(self.tmp.name) / "legacy.sqlite3")
        legacy = sqlite3.connect(legacy_path)
        try:
            legacy.execute("""CREATE TABLE oauth_credentials (
                owner_id TEXT NOT NULL, provider_id TEXT NOT NULL, account_id TEXT NOT NULL,
                access_key_id TEXT NOT NULL, access_ciphertext BLOB NOT NULL,
                refresh_key_id TEXT, refresh_ciphertext BLOB, refresh_digest TEXT,
                expires_at INTEGER NOT NULL, scopes_json TEXT NOT NULL,
                version INTEGER NOT NULL, connected_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                PRIMARY KEY(owner_id, provider_id, account_id)
            )""")
            legacy.execute("""INSERT INTO oauth_credentials
                VALUES ('owner-a','upwork','acct-1','key',X'00',NULL,NULL,NULL,2000,'[]',1,900,900)""")
            legacy.commit()
        finally:
            legacy.close()
        migrated = SQLiteOAuthCredentialVault(
            legacy_path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )
        with migrated._connect() as db:
            columns = {row[1]: row for row in db.execute("PRAGMA table_info(oauth_credentials)")}
            row = db.execute("""SELECT credential_generation,refresh_state
                FROM oauth_credentials WHERE owner_id='owner-a' AND provider_id='upwork' AND account_id='acct-1'""").fetchone()
        self.assertIn("refresh_state", columns)
        self.assertIn("credential_generation", columns)
        self.assertRegex(row[0], r"^[0-9a-f]{64}$")
        self.assertEqual(row[1], "ready")
        # Reopening is idempotent and preserves the generated grant identity.
        reopened = SQLiteOAuthCredentialVault(
            legacy_path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )
        with reopened._connect() as db:
            self.assertEqual(db.execute("SELECT credential_generation FROM oauth_credentials").fetchone()[0], row[0])

    def test_concurrent_legacy_schema_migration_is_serialized(self):
        legacy_path = str(Path(self.tmp.name) / "concurrent-legacy.sqlite3")
        legacy = sqlite3.connect(legacy_path)
        try:
            legacy.execute("""CREATE TABLE oauth_credentials (
                owner_id TEXT NOT NULL, provider_id TEXT NOT NULL, account_id TEXT NOT NULL,
                access_key_id TEXT NOT NULL, access_ciphertext BLOB NOT NULL,
                refresh_key_id TEXT, refresh_ciphertext BLOB, refresh_digest TEXT,
                expires_at INTEGER NOT NULL, scopes_json TEXT NOT NULL,
                version INTEGER NOT NULL, connected_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                PRIMARY KEY(owner_id, provider_id, account_id)
            )""")
            legacy.execute("""INSERT INTO oauth_credentials
                VALUES ('owner-a','upwork','acct-1','key',X'00',NULL,NULL,NULL,2000,'[]',1,900,900)""")
            legacy.commit()
        finally:
            legacy.close()

        barrier = threading.Barrier(4)
        errors = []
        instances = []
        def initialize():
            try:
                barrier.wait(timeout=5)
                instances.append(SQLiteOAuthCredentialVault(
                    legacy_path, cipher=TestOnlyCipher(), hmac_key=b"h" * 32,
                    clock=lambda: 1000,
                ))
            except Exception as exc:
                errors.append(exc)

        workers = [threading.Thread(target=initialize) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=15)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(len(instances), 4)
        with instances[0]._connect() as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(oauth_credentials)")}
            generation, state = db.execute(
                "SELECT credential_generation,refresh_state FROM oauth_credentials"
            ).fetchone()
        self.assertIn("credential_generation", columns)
        self.assertIn("refresh_state", columns)
        self.assertRegex(generation, r"^[0-9a-f]{64}$")
        self.assertEqual(state, "ready")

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
        self.assertRegex(record.credential_generation, r"^[0-9a-f]{64}$")
        self.assertNotIn("access.token-1", repr(record))

    def test_owner_and_account_isolation(self):
        self.store()
        self.assertIsNone(self.vault.get(owner_id="owner-b", provider_id="upwork", account_id="acct-1"))
        self.assertIsNone(self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="other"))
        self.vault.store(owner_id="owner-b", provider_id="upwork", account_id="acct-1",
                         access_token="other.access", refresh_token=None, expires_at=2000, scopes=[])
        self.assertEqual(len(self.vault.list_accounts(owner_id="owner-a")), 1)
        self.assertEqual(len(self.vault.list_accounts(owner_id="owner-b")), 1)

    def test_explicit_empty_credential_generation_is_rejected(self):
        with self.assertRaisesRegex(OAuthCredentialError, "invalid_credential_generation"):
            self.vault.store(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                access_token="access.token", refresh_token=None, expires_at=2000,
                scopes=[], credential_generation="",
            )

    def test_uncertain_credential_can_be_reauthorized_with_generation_fence(self):
        self.store()
        old = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertTrue(self.vault.begin_refresh(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=old.version, expected_refresh_token=old.refresh_token,
        ))
        self.assertTrue(self.vault.mark_refresh_uncertain(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=old.version,
        ))
        new_generation = "a" * 64
        version = self.vault.replace_uncertain(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=old.version,
            expected_credential_generation=old.credential_generation,
            access_token="fresh.access", refresh_token="fresh.refresh",
            expires_at=2500, scopes=["profile:read"],
            credential_generation=new_generation,
        )
        current = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual(version, old.version + 1)
        self.assertEqual(current.version, version)
        self.assertEqual(current.access_token, "fresh.access")
        self.assertEqual(current.refresh_token, "fresh.refresh")
        self.assertEqual(current.credential_generation, new_generation)
        self.assertEqual(current.refresh_state, "ready")

    def test_uncertain_reauthorization_rejects_stale_version_or_generation(self):
        self.store()
        old = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.vault.begin_refresh(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                                 expected_version=old.version, expected_refresh_token=old.refresh_token)
        self.vault.mark_refresh_uncertain(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                                          expected_version=old.version)
        args = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                    expected_version=old.version, expected_credential_generation=old.credential_generation,
                    access_token="fresh.access", refresh_token=None, expires_at=2500,
                    scopes=[], credential_generation="b" * 64)
        with self.assertRaisesRegex(OAuthCredentialError, "stale_uncertain_credential"):
            self.vault.replace_uncertain(**{**args, "expected_version": old.version + 1})
        with self.assertRaisesRegex(OAuthCredentialError, "stale_uncertain_credential"):
            self.vault.replace_uncertain(**{**args, "expected_credential_generation": "c" * 64})
        self.assertEqual(self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1").refresh_state,
                         "uncertain")

    def test_uncertain_reauthorization_rejects_ready_or_in_progress_grant(self):
        self.store()
        old = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        args = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                    expected_version=old.version, expected_credential_generation=old.credential_generation,
                    access_token="fresh.access", refresh_token=None, expires_at=2500,
                    scopes=[], credential_generation="d" * 64)
        with self.assertRaisesRegex(OAuthCredentialError, "stale_uncertain_credential"):
            self.vault.replace_uncertain(**args)

        self.assertTrue(self.vault.begin_refresh(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=old.version, expected_refresh_token=old.refresh_token,
        ))
        with self.assertRaisesRegex(OAuthCredentialError, "stale_uncertain_credential"):
            self.vault.replace_uncertain(**args)
        current = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual(current.refresh_state, "in_progress")

    def test_duplicate_store_rejected(self):
        self.store()
        with self.assertRaisesRegex(OAuthCredentialError, "credential_already_exists"):
            self.store()

    def test_refresh_rotation_is_compare_and_swap_and_one_time(self):
        self.store()
        initial_generation = self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ).credential_generation
        self.assertTrue(self.vault.begin_refresh(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                                expected_version=1, expected_refresh_token="refresh.token-1"))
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
        self.assertEqual(record.credential_generation, initial_generation)
        with self.assertRaisesRegex(OAuthCredentialError, "stale_refresh_generation"):
            self.vault.rotate(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                expected_version=1, expected_refresh_token="refresh.token-1",
                access_token="access.token-3", refresh_token="refresh.token-3",
                expires_at=3000, scopes=["jobs:read"],
            )

    def test_reauthorization_gets_new_stable_generation_even_when_version_restarts(self):
        self.store()
        first = self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        )
        self.assertTrue(self.vault.disconnect(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=first.version, credential_generation=first.credential_generation,
        ))
        self.store()
        second = self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        )
        self.assertEqual(first.version, second.version)
        self.assertNotEqual(first.credential_generation, second.credential_generation)
        self.assertFalse(self.vault.disconnect(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=first.version, credential_generation=first.credential_generation,
        ))
        self.assertEqual(self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ).credential_generation, second.credential_generation)

    def test_rotation_without_durable_refresh_claim_is_rejected(self):
        self.store()
        with self.assertRaisesRegex(OAuthCredentialError, "stale_refresh_generation"):
            self.vault.rotate(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                expected_version=1, expected_refresh_token="refresh.token-1",
                access_token="access.token-2", refresh_token="refresh.token-2",
                expires_at=3000, scopes=["jobs:read"],
            )
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual(record.version, 1)
        self.assertEqual(record.refresh_state, "ready")

    def test_refresh_claim_is_single_use_and_uncertainty_survives_restart(self):
        self.store()
        kwargs = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                      expected_version=1, expected_refresh_token="refresh.token-1")
        self.assertTrue(self.vault.begin_refresh(**kwargs))
        self.assertFalse(self.vault.begin_refresh(**kwargs))
        self.assertTrue(self.vault.mark_refresh_uncertain(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=1,
        ))
        restarted = SQLiteOAuthCredentialVault(
            self.path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )
        record = restarted.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual(record.refresh_state, "uncertain")
        self.assertFalse(restarted.begin_refresh(**kwargs))

    def test_process_restart_preserves_in_progress_refresh_claim(self):
        self.store()
        kwargs = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                      expected_version=1, expected_refresh_token="refresh.token-1")
        self.assertTrue(self.vault.begin_refresh(**kwargs))
        restarted = SQLiteOAuthCredentialVault(
            self.path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )
        record = restarted.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual(record.refresh_state, "in_progress")
        self.assertFalse(restarted.begin_refresh(**kwargs))
        self.assertEqual(record.refresh_token, "refresh.token-1")

    def test_refresh_token_is_retained_when_rotation_response_omits_it(self):
        self.store()
        self.assertTrue(self.vault.begin_refresh(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=1, expected_refresh_token="refresh.token-1",
        ))
        self.vault.rotate(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=1, expected_refresh_token="refresh.token-1",
            access_token="access.token-2", refresh_token=None,
            expires_at=3000, scopes=["jobs:read"],
        )
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertEqual(record.refresh_token, "refresh.token-1")
        self.assertTrue(self.vault.begin_refresh(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=2, expected_refresh_token="refresh.token-1",
        ))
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

    def test_disconnect_claim_blocks_refresh_and_finishes_fenced_delete(self):
        self.store()
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        kwargs = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                      expected_version=record.version,
                      credential_generation=record.credential_generation)
        self.assertTrue(self.vault.begin_disconnect(**kwargs))
        self.assertFalse(self.vault.begin_refresh(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version, expected_refresh_token="refresh.token-1",
        ))
        self.assertTrue(self.vault.mark_disconnect_outcome_unknown(**kwargs))
        self.assertTrue(self.vault.record_disconnect_outcome(**kwargs, remote_outcome="succeeded"))
        self.assertTrue(self.vault.finish_disconnect(**kwargs))
        self.assertIsNone(self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1"))

    def test_refresh_uncertainty_cannot_authorize_finish_disconnect(self):
        self.store()
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertTrue(self.vault.begin_refresh(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version, expected_refresh_token=record.refresh_token,
        ))
        self.assertTrue(self.vault.mark_refresh_uncertain(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version,
        ))
        self.assertFalse(self.vault.finish_disconnect(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version, credential_generation=record.credential_generation,
        ))
        self.assertIsNotNone(self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ))

    def test_durable_disconnect_operation_blocks_reauthorization_and_generic_delete(self):
        self.store()
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        kwargs = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                      expected_version=record.version,
                      credential_generation=record.credential_generation)
        self.assertTrue(self.vault.begin_disconnect(**kwargs))
        operation = self.vault.get_disconnect_operation(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        )
        self.assertEqual(operation["state"], "pending")
        self.assertIsNone(self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ))
        self.assertIsNotNone(self.vault.get_for_disconnect(**kwargs))
        self.assertIsNone(self.vault.get_for_disconnect(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version + 1,
            credential_generation=record.credential_generation,
        ))
        self.assertTrue(self.vault.mark_disconnect_outcome_unknown(**kwargs))
        with self.assertRaisesRegex(OAuthCredentialError, "disconnect_operation_unresolved"):
            self.vault.disconnect(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1"
            )
        with self.assertRaisesRegex(OAuthCredentialError, "disconnect_operation_unresolved"):
            self.vault.store(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                access_token="fresh.access", refresh_token="fresh.refresh",
                expires_at=2500, scopes=[], credential_generation="b" * 64,
            )
        with self.assertRaisesRegex(OAuthCredentialError, "disconnect_operation_unresolved"):
            self.vault.replace_uncertain(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                expected_version=record.version,
                expected_credential_generation=record.credential_generation,
                access_token="fresh.access", refresh_token="fresh.refresh",
                expires_at=2500, scopes=[], credential_generation="c" * 64,
            )
        with self.assertRaisesRegex(OAuthCredentialError, "disconnect_operation_unresolved"):
            self.vault.discard_unregistered_grant(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                expected_version=record.version,
                credential_generation=record.credential_generation,
            )
        self.assertIsNotNone(self.vault.get_for_disconnect(**kwargs))

    def test_disconnect_operation_survives_credential_deletion_and_restart(self):
        self.store()
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        kwargs = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                      expected_version=record.version,
                      credential_generation=record.credential_generation)
        self.assertTrue(self.vault.begin_disconnect(**kwargs))
        self.assertTrue(self.vault.mark_disconnect_outcome_unknown(**kwargs))
        self.assertTrue(self.vault.record_disconnect_outcome(**kwargs, remote_outcome="succeeded"))
        self.assertTrue(self.vault.finish_disconnect(**kwargs))
        restarted = SQLiteOAuthCredentialVault(
            self.path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )
        self.assertIsNone(restarted.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ))
        with restarted._connect() as db:
            row = db.execute("""SELECT state,remote_outcome FROM oauth_disconnect_operations
                WHERE owner_id='owner-a' AND provider_id='upwork' AND account_id='acct-1'""").fetchone()
        self.assertEqual(row, ("local_deleted", "succeeded"))
        self.assertIsNone(restarted.get_disconnect_operation(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ))

    def test_unknown_disconnect_requires_operator_resolution_before_local_delete_and_reauth(self):
        self.store()
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        kwargs = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                      expected_version=record.version,
                      credential_generation=record.credential_generation)
        self.assertTrue(self.vault.begin_disconnect(**kwargs))
        self.assertTrue(self.vault.mark_disconnect_outcome_unknown(**kwargs))
        self.assertFalse(self.vault.finish_disconnect(**kwargs))
        restarted = SQLiteOAuthCredentialVault(
            self.path, cipher=self.cipher, hmac_key=b"h" * 32, clock=lambda: 1000
        )
        self.assertIsNone(restarted.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ))
        self.assertIsNotNone(restarted.get_for_disconnect(**kwargs))
        with self.assertRaisesRegex(OAuthCredentialError, "disconnect_operation_unresolved"):
            restarted.store(
                owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                access_token="fresh.access", refresh_token="fresh.refresh",
                expires_at=2500, scopes=[], credential_generation="d" * 64,
            )
        self.assertTrue(restarted.resolve_disconnect_outcome(
            **kwargs, remote_outcome="succeeded",
            resolution_reference="provider-audit-123",
        ))
        self.assertTrue(restarted.finish_disconnect(**kwargs))
        self.assertIsNone(restarted.get_disconnect_operation(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ))
        restarted.store(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            access_token="fresh.access", refresh_token="fresh.refresh",
            expires_at=2500, scopes=[], credential_generation="e" * 64,
        )

    def test_remote_success_cannot_be_recorded_before_network_boundary(self):
        self.store()
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        kwargs = dict(owner_id="owner-a", provider_id="upwork", account_id="acct-1",
                      expected_version=record.version,
                      credential_generation=record.credential_generation)
        self.assertTrue(self.vault.begin_disconnect(**kwargs))
        self.assertFalse(self.vault.record_disconnect_outcome(
            **kwargs, remote_outcome="succeeded"
        ))
        self.assertTrue(self.vault.mark_disconnect_outcome_unknown(**kwargs))
        self.assertTrue(self.vault.record_disconnect_outcome(
            **kwargs, remote_outcome="succeeded"
        ))
        operation = self.vault.get_disconnect_operation(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        )
        self.assertEqual(operation["remote_outcome"], "succeeded")
        self.assertTrue(self.vault.finish_disconnect(**kwargs))

    def test_authorization_compensation_requires_ready_exact_generation(self):
        self.store()
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertFalse(self.vault.discard_unregistered_grant(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version + 1,
            credential_generation=record.credential_generation,
        ))
        self.assertTrue(self.vault.discard_unregistered_grant(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version,
            credential_generation=record.credential_generation,
        ))
        self.assertIsNone(self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ))

    def test_disconnect_claim_cannot_race_an_in_progress_refresh(self):
        self.store()
        record = self.vault.get(owner_id="owner-a", provider_id="upwork", account_id="acct-1")
        self.assertTrue(self.vault.begin_refresh(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version, expected_refresh_token="refresh.token-1",
        ))
        self.assertFalse(self.vault.begin_disconnect(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1",
            expected_version=record.version, credential_generation=record.credential_generation,
        ))
        self.assertEqual(self.vault.get(
            owner_id="owner-a", provider_id="upwork", account_id="acct-1"
        ).refresh_state, "in_progress")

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


if __name__ == "__main__":
    unittest.main()
