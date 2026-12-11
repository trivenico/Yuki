from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_runtime import SandboxRuntimeError


class SandboxAttestationChallengeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = Path(self.temp_dir.name) / "challenges.sqlite3"
        self.store = SandboxAttestationChallengeStore(self.database)
        self.binding = {
            "manifest_digest": "b" * 64,
            "runtime_instance_id": "container-42",
            "process_pid": 4242,
            "process_start_time_ticks": 987654,
            "host_boot_id": "01234567-89ab-cdef-0123-456789abcdef",
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def issue(self, **overrides):
        args = dict(self.binding)
        args.update(overrides)
        return self.store.issue(**args, ttl_seconds=30, now_unix=1000)

    def consume(self, challenge, **overrides):
        args = {
            "nonce": challenge.nonce,
            **self.binding,
            "now_unix": 1001,
        }
        args.update(overrides)
        return self.store.consume_verified(**args)

    def test_issues_random_nonce_bound_to_exact_runtime_and_manifest(self):
        first = self.issue()
        second = self.issue()
        self.assertNotEqual(first.nonce, second.nonce)
        self.assertEqual(len(first.nonce), 64)
        self.assertEqual(first.manifest_digest, self.binding["manifest_digest"])
        self.assertEqual(first.runtime_instance_id, "container-42")
        self.assertEqual(first.expires_at_unix - first.issued_at_unix, 30)

    def test_consumes_challenge_once_and_persists_across_store_instances(self):
        challenge = self.issue()
        receipt = self.consume(challenge)
        self.assertEqual(receipt.status, "consumed")
        reopened = SandboxAttestationChallengeStore(self.database)
        with self.assertRaises(SandboxRuntimeError):
            reopened.consume_verified(
                nonce=challenge.nonce,
                **self.binding,
                now_unix=1002,
            )

    def test_rejects_mismatched_binding_without_consuming_challenge(self):
        challenge = self.issue()
        with self.assertRaises(SandboxRuntimeError):
            self.consume(challenge, runtime_instance_id="other-container")
        receipt = self.consume(challenge)
        self.assertEqual(receipt.status, "consumed")

    def test_expired_challenge_is_marked_and_cannot_be_replayed(self):
        challenge = self.issue()
        with self.assertRaises(SandboxRuntimeError):
            self.consume(challenge, now_unix=1030)
        with self.assertRaises(SandboxRuntimeError):
            self.consume(challenge, now_unix=1002)

    def test_rejects_invalid_ttl_and_binding(self):
        with self.assertRaises(SandboxRuntimeError):
            self.store.issue(**self.binding, ttl_seconds=0, now_unix=1000)
        with self.assertRaises(SandboxRuntimeError):
            self.store.issue(
                **{**self.binding, "manifest_digest": "bad"},
                ttl_seconds=30, now_unix=1000,
            )

    def test_concurrent_consumers_can_only_consume_once(self):
        challenge = self.issue()

        def attempt():
            try:
                self.consume(challenge)
                return "consumed"
            except SandboxRuntimeError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(lambda _: attempt(), range(8)))
        self.assertEqual(outcomes.count("consumed"), 1)
        self.assertEqual(outcomes.count("rejected"), 7)

    def test_prunes_only_after_retention_window(self):
        challenge = self.issue()
        self.consume(challenge)
        self.assertEqual(self.store.prune(now_unix=2000, retain_seconds=3600), 0)
        self.assertEqual(self.store.prune(now_unix=5000, retain_seconds=3600), 1)


if __name__ == "__main__":
    unittest.main()
