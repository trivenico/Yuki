from __future__ import annotations

import os
import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.workload_credential_state import SQLiteWorkloadCredentialState


class SQLiteWorkloadCredentialStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = 1_800_000_000
        self.path = Path(self.tmp.name) / "private" / "credentials.sqlite3"
        self.state = SQLiteWorkloadCredentialState(self.path, clock=lambda: self.now)

    def tearDown(self):
        self.tmp.cleanup()

    def test_consumes_each_credential_once_and_persists_across_instances(self):
        self.assertTrue(self.state.consume_once("issuer-a", "token-a", self.now + 60))
        self.assertFalse(self.state.consume_once("issuer-a", "token-a", self.now + 60))
        reopened = SQLiteWorkloadCredentialState(self.path, clock=lambda: self.now)
        self.assertFalse(reopened.consume_once("issuer-a", "token-a", self.now + 60))

    def test_concurrent_consumption_has_exactly_one_winner(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda _: self.state.consume_once("issuer-a", "contended", self.now + 60),
                range(8),
            ))
        self.assertEqual(sum(results), 1)

    def test_revoked_credentials_cannot_be_consumed(self):
        self.assertTrue(self.state.revoke("issuer-a", "token-a", self.now + 60))
        self.assertTrue(self.state.is_revoked("issuer-a", "token-a"))
        self.assertFalse(self.state.consume_once("issuer-a", "token-a", self.now + 60))
        self.assertFalse(self.state.revoke("issuer-a", "token-a", self.now + 60))

    def test_expired_credentials_are_not_consumed_or_revoked(self):
        self.assertFalse(self.state.consume_once("issuer-a", "expired", self.now))
        self.assertFalse(self.state.revoke("issuer-a", "expired", self.now))
        self.assertFalse(self.state.is_revoked("issuer-a", "expired"))

    def test_purge_is_bounded_and_removes_expired_state(self):
        self.state.consume_once("issuer-a", "old-1", self.now + 1)
        self.state.revoke("issuer-a", "old-2", self.now + 1)
        self.now += 2
        self.assertEqual(self.state.purge_expired(limit=1), 1)
        self.assertEqual(self.state.purge_expired(limit=1), 1)
        self.assertEqual(self.state.purge_expired(limit=1), 0)

    def test_rejects_invalid_identity_expiry_and_limits(self):
        for issuer, token_id in (("", "id"), ("issuer", ""), ("issuer ", "id")):
            with self.subTest(issuer=issuer, token_id=token_id), self.assertRaises(ValueError):
                self.state.is_revoked(issuer, token_id)
        with self.assertRaises(ValueError):
            self.state.consume_once("issuer", "id", True)
        with self.assertRaises(ValueError):
            self.state.purge_expired(limit=0)

    @unittest.skipUnless(os.name == "posix", "POSIX permissions only")
    def test_database_and_parent_are_private(self):
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
