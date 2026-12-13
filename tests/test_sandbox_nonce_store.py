import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.sandbox_nonce_store import SQLiteSandboxNonceStore


class SQLiteSandboxNonceStoreTests(unittest.TestCase):
    def test_nonce_can_be_consumed_once_across_concurrent_store_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "nonces.sqlite3")
            stores = [SQLiteSandboxNonceStore(path) for _ in range(8)]
            nonce = "a" * 64
            def consume(store):
                return store.consume(
                    nonce=nonce,
                    expires_at_unix_ns=2_000_000_000,
                    now_unix_ns=1_000_000_000,
                )
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(consume, stores))
            self.assertEqual(results.count(True), 1)
            self.assertEqual(results.count(False), 7)

    def test_rejects_invalid_nonce_and_expired_consumption(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteSandboxNonceStore(str(Path(directory) / "nonces.sqlite3"))
            with self.assertRaises(ValueError):
                store.consume(nonce="not-a-nonce", expires_at_unix_ns=20, now_unix_ns=10)
            self.assertFalse(store.consume(
                nonce="b" * 64, expires_at_unix_ns=10, now_unix_ns=11,
            ))


if __name__ == "__main__":
    unittest.main()
