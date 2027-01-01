import hashlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.auth import BuiltInAuthService


class AuthSessionRetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.auth = BuiltInAuthService(
            str(Path(self.tmp.name) / "auth.sqlite3"),
            password_iterations=100_000,
            session_ttl_seconds=3600,
        )
        self.auth.bootstrap_admin("retention.root", "A sufficiently long password 8!")

    def test_cleanup_removes_old_sessions_but_preserves_recent_and_pending_revocations(self):
        expired = self.auth.authenticate("retention.root", "A sufficiently long password 8!")
        revoked = self.auth.authenticate("retention.root", "A sufficiently long password 8!")
        recent = self.auth.authenticate("retention.root", "A sufficiently long password 8!")
        revoked_hash = hashlib.sha256(revoked.token.encode("utf-8")).hexdigest()

        def fail_delivery(_token_hash):
            raise RuntimeError("simulated host revocation outage")

        self.auth.set_session_revocation_handler(fail_delivery)
        self.assertTrue(self.auth.revoke_session(revoked.token))
        old = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        with self.auth._connect() as db:
            db.execute(
                "UPDATE auth_sessions SET expires_at=? WHERE token_hash=?",
                (old, hashlib.sha256(expired.token.encode("utf-8")).hexdigest()),
            )
            db.execute(
                "UPDATE auth_sessions SET revoked_at=? WHERE token_hash=?",
                (old, revoked_hash),
            )

        self.assertEqual(self.auth.cleanup_sessions(retention_days=30, limit=10), 2)
        self.assertIsNone(self.auth.resolve_session(expired.token))
        self.assertIsNone(self.auth.resolve_session(revoked.token))
        self.assertIsNotNone(self.auth.resolve_session(recent.token))
        self.assertIn(revoked_hash, self.auth.pending_session_revocations())

    def test_cleanup_is_bounded(self):
        tokens = [
            self.auth.authenticate("retention.root", "A sufficiently long password 8!")
            for _ in range(3)
        ]
        old = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        with self.auth._connect() as db:
            db.executemany(
                "UPDATE auth_sessions SET expires_at=? WHERE token_hash=?",
                [
                    (old, hashlib.sha256(item.token.encode("utf-8")).hexdigest())
                    for item in tokens
                ],
            )

        self.assertEqual(self.auth.cleanup_sessions(retention_days=30, limit=2), 2)
        with self.auth._connect() as db:
            remaining = db.execute(
                "SELECT COUNT(*) FROM auth_sessions WHERE expires_at=?",
                (old,),
            ).fetchone()[0]
        self.assertEqual(remaining, 1)

    def test_cleanup_rejects_invalid_bounds(self):
        for value in (True, 0, 366, 1.5, "30"):
            with self.subTest(retention_days=value):
                with self.assertRaises(ValueError):
                    self.auth.cleanup_sessions(retention_days=value)
        for value in (True, 0, 10001, 1.5, "10"):
            with self.subTest(limit=value):
                with self.assertRaises(ValueError):
                    self.auth.cleanup_sessions(limit=value)


if __name__ == "__main__":
    unittest.main()
