import sqlite3
import os
import stat
from contextlib import closing
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.oauth_transactions import OAuthTransactionError, SQLiteOAuthTransactionStore


class OAuthTransactionStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "oauth.sqlite3")
        self.now = [1_800_000_000]
        self.store = self._store()

    def tearDown(self):
        self.temp.cleanup()

    def _store(self, **overrides):
        options = {
            "database_path": self.path,
            "hmac_key": b"h" * 32,
            "encrypt": lambda value: b"cipher:" + value[::-1],
            "decrypt": lambda value: value[len(b"cipher:"):][::-1],
            "clock": lambda: self.now[0],
            "max_ttl_seconds": 900,
        }
        options.update(overrides)
        return SQLiteOAuthTransactionStore(**options)

    def _create(self, state="state-random-123", **overrides):
        values = {
            "state": state,
            "code_verifier": "pkce-verifier-secret",
            "owner_id": "owner-123",
            "session_id": "session-456",
            "redirect_uri": "https://yuki.example/callback",
            "issuer": "https://login.example",
            "resource": "https://mcp.example/mcp",
            "ttl_seconds": 600,
        }
        values.update(overrides)
        return self.store.create(**values)

    def test_existing_transaction_schema_is_migrated_for_oidc_nonce(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TABLE oauth_transactions")
            db.execute("""CREATE TABLE oauth_transactions (
                state_digest TEXT PRIMARY KEY, owner_digest TEXT NOT NULL,
                session_digest TEXT NOT NULL, verifier_ciphertext BLOB NOT NULL,
                redirect_uri TEXT NOT NULL, issuer TEXT NOT NULL, resource TEXT NOT NULL,
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, consumed_at INTEGER
            )""")
        migrated = self._store()
        with closing(sqlite3.connect(self.path)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(oauth_transactions)")}
        self.assertIn("oidc_nonce_ciphertext", columns)
        migrated.create(
            state="legacy-schema-state-123", code_verifier="verifier",
            owner_id="owner", session_id="session",
            redirect_uri="https://yuki.example/callback",
            issuer="https://login.example", resource="https://mcp.example",
            oidc_nonce="nonce-value-1234567890",
        )
        result = migrated.consume(
            state="legacy-schema-state-123", owner_id="owner", session_id="session"
        )
        self.assertEqual(result.oidc_nonce, "nonce-value-1234567890")

    def test_transaction_database_is_owner_only_on_posix(self):
        if os.name != "posix":
            self.skipTest("POSIX permission semantics")
        self.assertEqual(stat.S_IMODE(Path(self.path).stat().st_mode), 0o600)

    def test_round_trip_and_persistence_across_restart(self):
        expires = self._create()
        restarted = self._store()
        result = restarted.consume(
            state="state-random-123", owner_id="owner-123", session_id="session-456"
        )
        self.assertEqual(result.code_verifier, "pkce-verifier-secret")
        self.assertEqual(result.redirect_uri, "https://yuki.example/callback")
        self.assertEqual(result.issuer, "https://login.example")
        self.assertEqual(result.resource, "https://mcp.example/mcp")
        self.assertEqual(result.expires_at, expires)

    def test_oidc_nonce_is_encrypted_and_bound_to_consumed_transaction(self):
        nonce = "oidc-nonce-value-1234567890"
        self._create(oidc_nonce=nonce)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT oidc_nonce_ciphertext FROM oauth_transactions").fetchone()
        self.assertIsNotNone(row[0])
        self.assertNotIn(nonce.encode("utf-8"), bytes(row[0]))
        result = self.store.consume(
            state="state-random-123", owner_id="owner-123", session_id="session-456"
        )
        self.assertEqual(result.oidc_nonce, nonce)

    def test_ciphertext_cannot_be_swapped_between_transactions(self):
        self._create(state="state-random-123")
        self._create(state="second-state-random-456")
        with closing(sqlite3.connect(self.path)) as db:
            first, second = db.execute(
                "SELECT state_digest, verifier_ciphertext FROM oauth_transactions ORDER BY rowid"
            ).fetchall()
            db.execute(
                "UPDATE oauth_transactions SET verifier_ciphertext=? WHERE state_digest=?",
                (second[1], first[0]),
            )
            db.commit()
        with self.assertRaisesRegex(OAuthTransactionError, "verifier_decryption_failed"):
            self.store.consume(
                state="state-random-123", owner_id="owner-123", session_id="session-456"
            )

    def test_legacy_transaction_without_oidc_nonce_remains_compatible(self):
        self._create()
        result = self.store.consume(
            state="state-random-123", owner_id="owner-123", session_id="session-456"
        )
        self.assertIsNone(result.oidc_nonce)

    def test_sensitive_values_are_not_stored_in_plaintext(self):
        self._create()
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT state_digest, owner_digest, session_digest, verifier_ciphertext "
                "FROM oauth_transactions"
            ).fetchone()
        for raw in (b"state-random-123", b"owner-123", b"session-456", b"pkce-verifier-secret"):
            self.assertNotIn(raw, [str(row[0]).encode(), str(row[1]).encode(),
                                   str(row[2]).encode(), bytes(row[3])])

    def test_owner_or_session_mismatch_does_not_consume_transaction(self):
        self._create()
        for kwargs, error in (
            ({"owner_id": "other", "session_id": "session-456"}, "transaction_owner_mismatch"),
            ({"owner_id": "owner-123", "session_id": "other"}, "transaction_session_mismatch"),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(OAuthTransactionError, error):
                self.store.consume(state="state-random-123", **kwargs)
        result = self.store.consume(
            state="state-random-123", owner_id="owner-123", session_id="session-456"
        )
        self.assertEqual(result.code_verifier, "pkce-verifier-secret")

    def test_state_can_only_be_consumed_once(self):
        self._create()
        args = dict(state="state-random-123", owner_id="owner-123", session_id="session-456")
        self.store.consume(**args)
        with self.assertRaisesRegex(OAuthTransactionError, "transaction_already_consumed"):
            self.store.consume(**args)

    def test_concurrent_consumers_have_exactly_one_winner(self):
        self._create()
        barrier = threading.Barrier(2)
        def consume():
            barrier.wait()
            try:
                self.store.consume(
                    state="state-random-123", owner_id="owner-123", session_id="session-456"
                )
                return "success"
            except OAuthTransactionError as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: consume(), range(2)))
        self.assertEqual(outcomes.count("success"), 1)
        self.assertEqual(outcomes.count("transaction_already_consumed"), 1)

    def test_expired_transaction_is_rejected_and_consumed(self):
        self._create(ttl_seconds=60)
        self.now[0] += 60
        args = dict(state="state-random-123", owner_id="owner-123", session_id="session-456")
        with self.assertRaisesRegex(OAuthTransactionError, "transaction_expired"):
            self.store.consume(**args)
        with self.assertRaisesRegex(OAuthTransactionError, "transaction_already_consumed"):
            self.store.consume(**args)

    def test_new_authorization_opportunistically_purges_old_expired_rows(self):
        self._create(state="old-state-123456789")
        self.now[0] += 86400 + 700
        self._create(state="new-state-123456789")
        with closing(sqlite3.connect(self.path)) as db:
            states = db.execute("SELECT COUNT(*) FROM oauth_transactions").fetchone()[0]
        self.assertEqual(states, 1)
        with self.assertRaisesRegex(OAuthTransactionError, "transaction_not_found"):
            self.store.consume(
                state="old-state-123456789", owner_id="owner-123", session_id="session-456"
            )

    def test_duplicate_state_and_ttl_bounds_are_rejected(self):
        self._create()
        with self.assertRaisesRegex(OAuthTransactionError, "duplicate_transaction_state"):
            self._create()
        for ttl in (0, 59, 901, True):
            with self.subTest(ttl=ttl), self.assertRaises(OAuthTransactionError):
                self._create(state="state-" + str(ttl), ttl_seconds=ttl)

    def test_encryption_failure_does_not_create_transaction(self):
        broken = self._store(encrypt=lambda value: (_ for _ in ()).throw(RuntimeError()))
        with self.assertRaisesRegex(OAuthTransactionError, "verifier_encryption_failed"):
            broken.create(
                state="another-state", code_verifier="verifier", owner_id="owner",
                session_id="session", redirect_uri="https://yuki.example/callback",
                issuer="https://login.example", resource="https://mcp.example/mcp",
            )
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM oauth_transactions").fetchone()[0], 0)

    def test_decryption_failure_consumes_transaction_fail_closed(self):
        self._create()
        broken = self._store(decrypt=lambda value: (_ for _ in ()).throw(RuntimeError()))
        args = dict(state="state-random-123", owner_id="owner-123", session_id="session-456")
        with self.assertRaisesRegex(OAuthTransactionError, "verifier_decryption_failed"):
            broken.consume(**args)
        with self.assertRaisesRegex(OAuthTransactionError, "transaction_already_consumed"):
            self.store.consume(**args)

    def test_purge_expired_retains_recent_transactions(self):
        self._create()
        self._create(state="second-state")
        self.now[0] += 600
        self.assertEqual(self.store.purge_expired(retention_seconds=0), 2)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM oauth_transactions").fetchone()[0], 0)

    def test_requires_separate_strong_hmac_key_and_cipher(self):
        with self.assertRaises(ValueError):
            self._store(hmac_key=b"short")
        with self.assertRaises(ValueError):
            self._store(encrypt=None)
        with self.assertRaises(ValueError):
            self._store(max_ttl_seconds=3600)


if __name__ == "__main__":
    unittest.main()
