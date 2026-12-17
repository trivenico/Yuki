import hashlib
import tempfile
import threading
import unittest
from pathlib import Path

from core.cloud_consent_store import SQLiteCloudConsentStore


class SQLiteCloudConsentStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = [1000.0]
        self.path = str(Path(self.temp.name) / "consent.sqlite3")
        self.store = SQLiteCloudConsentStore(self.path, clock=lambda: self.now[0])
        self.binding = dict(
            owner_id="owner-1", task_id="summarize", classification="public",
            prompt_digest=hashlib.sha256(b"hello").hexdigest(),
            destination_digest=hashlib.sha256(b"provider:model:endpoint").hexdigest(),
        )

    def tearDown(self):
        self.temp.cleanup()

    def issue(self, **kwargs):
        return self.store.issue(**(self.binding | kwargs))

    def test_grant_is_single_use_across_store_instances(self):
        token = self.issue()
        second = SQLiteCloudConsentStore(self.path, clock=lambda: self.now[0])
        self.assertTrue(second.consume(token=token, **self.binding))
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_exact_binding_is_required(self):
        token = self.issue()
        wrong = self.binding | {"task_id": "other-task"}
        self.assertFalse(self.store.consume(token=token, **wrong))
        self.assertTrue(self.store.consume(token=token, **self.binding))

    def test_expired_grant_is_rejected(self):
        token = self.issue(ttl_seconds=5)
        self.now[0] += 5
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_revoked_grant_is_rejected(self):
        token = self.issue()
        self.assertTrue(self.store.revoke(token=token, owner_id="owner-1"))
        self.assertFalse(self.store.consume(token=token, **self.binding))

    def test_only_public_classification_can_be_granted(self):
        with self.assertRaisesRegex(ValueError, "public_classification"):
            self.issue(classification="confidential")

    def test_ttl_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "ttl_out_of_range"):
            self.issue(ttl_seconds=901)

    def test_concurrent_consumers_have_exactly_one_winner(self):
        token = self.issue()
        barrier = threading.Barrier(2)
        outcomes = []
        def consume():
            barrier.wait()
            outcomes.append(self.store.consume(token=token, **self.binding))
        threads = [threading.Thread(target=consume) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), [False, True])

    def test_raw_owner_and_token_are_not_stored(self):
        token = self.issue()
        with open(self.path, "rb") as handle:
            raw = handle.read()
        self.assertNotIn(b"owner-1", raw)
        self.assertNotIn(token.encode(), raw)


if __name__ == "__main__":
    unittest.main()
