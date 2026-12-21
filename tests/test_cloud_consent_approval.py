import hashlib
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.authorization import Principal
from core.cloud_consent_approval import SQLiteOwnerApprovalReferenceStore
from core.cloud_consent_store import CloudConsentGrantService, SQLiteCloudConsentStore


class SQLiteOwnerApprovalReferenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = [1_800_000_000.0]
        self.path = Path(self.temp.name) / "owner-approvals.sqlite3"
        self.store = SQLiteOwnerApprovalReferenceStore(
            self.path, clock=lambda: self.now[0],
        )
        self.owner = Principal("owner-1", "human")
        self.other = Principal("owner-2", "human")
        self.binding = {
            "task_id": "summarize-public-report",
            "classification": "public",
            "prompt_digest": hashlib.sha256(b"exact prompt").hexdigest(),
            "destination_digest": hashlib.sha256(b"provider endpoint").hexdigest(),
        }

    def tearDown(self):
        self.temp.cleanup()

    def issue(self, **overrides):
        values = {**self.binding, **overrides}
        return self.store.issue(principal=self.owner, **values)

    def consume(self, reference, **overrides):
        values = {**self.binding, **overrides}
        return self.store.consume(
            principal=self.owner,
            approval_reference=reference,
            **values,
        )

    def test_exact_owner_request_approval_is_consumed_once(self):
        reference = self.issue()
        self.assertTrue(self.consume(reference))
        self.assertFalse(self.consume(reference))

    def test_mismatched_request_does_not_consume_correct_approval(self):
        reference = self.issue()
        self.assertFalse(self.consume(reference, task_id="different-task"))
        self.assertFalse(self.consume(reference, prompt_digest="f" * 64))
        self.assertFalse(self.consume(reference, destination_digest="e" * 64))
        self.assertTrue(self.consume(reference))

    def test_approval_is_bound_to_authenticated_human_owner(self):
        reference = self.issue()
        self.assertFalse(self.store.consume(
            principal=self.other,
            approval_reference=reference,
            **self.binding,
        ))
        self.assertTrue(self.consume(reference))

    def test_workload_principal_cannot_create_or_consume_owner_approval(self):
        with self.assertRaisesRegex(PermissionError, "authenticated_human_owner_required"):
            self.store.issue(
                principal=Principal("worker-1", "workload"),
                **self.binding,
            )
        reference = self.issue()
        self.assertFalse(self.store.consume(
            principal=Principal("worker-1", "workload"),
            approval_reference=reference,
            **self.binding,
        ))

    def test_expired_approval_is_rejected(self):
        reference = self.issue(ttl_seconds=1)
        self.now[0] += 1.0
        self.assertFalse(self.consume(reference))

    def test_expired_approval_cleanup_is_bounded(self):
        self.issue(ttl_seconds=1)
        self.issue(ttl_seconds=2)
        self.issue(ttl_seconds=3)
        self.now[0] += 3.0
        self.assertEqual(self.store.purge_expired(limit=2), 2)
        self.assertEqual(self.store.purge_expired(limit=2), 1)
        self.assertEqual(self.store.purge_expired(limit=2), 0)
        for invalid in (True, 0, -1, 10_001, 1.5):
            with self.subTest(limit=invalid):
                with self.assertRaises(ValueError):
                    self.store.purge_expired(limit=invalid)

    def test_revoke_invalidates_unused_reference(self):
        reference = self.issue()
        self.assertTrue(self.store.revoke(
            principal=self.owner, approval_reference=reference,
        ))
        self.assertFalse(self.consume(reference))
        self.assertFalse(self.store.revoke(
            principal=self.owner, approval_reference=reference,
        ))

    def test_invalid_classification_digest_and_ttl_are_rejected(self):
        for values in (
            {"classification": "confidential"},
            {"prompt_digest": "not-a-digest"},
            {"destination_digest": "g" * 64},
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    self.issue(**values)
        for ttl in (True, 0, 901, 1.5):
            with self.subTest(ttl=ttl):
                with self.assertRaises(ValueError):
                    self.issue(ttl_seconds=ttl)

    def test_only_hashes_of_owner_and_reference_are_persisted(self):
        reference = self.issue()
        raw = self.path.read_bytes()
        self.assertNotIn(b"owner-1", raw)
        self.assertNotIn(reference.encode("ascii"), raw)
        with sqlite3.connect(self.path) as db:
            stored = db.execute(
                "SELECT approval_hash, owner_hash, task_hash FROM owner_cloud_approvals"
            ).fetchone()
        self.assertEqual(stored[0], hashlib.sha256(reference.encode()).hexdigest())
        self.assertEqual(stored[1], hashlib.sha256(b"owner-1").hexdigest())
        self.assertEqual(stored[2], hashlib.sha256(self.binding["task_id"].encode()).hexdigest())

    def test_concurrent_consumers_have_exactly_one_winner(self):
        reference = self.issue()
        def attempt(_):
            return self.consume(reference)
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(attempt, range(16)))
        self.assertEqual(sum(outcomes), 1)


    def test_grant_service_consumes_durable_owner_approval_reference(self):
        reference = self.issue()
        grant_store = SQLiteCloudConsentStore(
            Path(self.temp.name) / "cloud-grants.sqlite3",
        )
        events = []
        grants = CloudConsentGrantService(
            grant_store,
            verify_owner_approval=self.store.consume,
            audit=lambda event: events.append(event),
        )
        grant = grants.issue(
            principal=self.owner,
            approval_reference=reference,
            **self.binding,
        )
        self.assertTrue(grant)
        self.assertEqual(
            [event["event"] for event in events],
            ["cloud_consent_grant_issue_requested", "cloud_consent_grant_issued"],
        )
        with self.assertRaisesRegex(PermissionError, "explicit_owner_approval_required"):
            grants.issue(
                principal=self.owner,
                approval_reference=reference,
                **self.binding,
            )


if __name__ == "__main__":
    unittest.main()
