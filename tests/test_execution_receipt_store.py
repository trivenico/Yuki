import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from core.sandbox_runtime import SandboxRuntimeError
from evaluation.execution_receipt_store import ExecutionReceiptStore


class ExecutionReceiptStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = str(Path(self.temp.name) / "receipts.sqlite3")
        self.store = ExecutionReceiptStore(
            self.database,
            trusted_runner_keys={"runner-key": bytes([1]) * 32},
        )

    def issue(self, **overrides):
        values = {
            "owner_id": "owner-a",
            "experiment_id": "experiment-a",
            "evaluation_run_id": "run-a",
            "candidate_digest": "a" * 64,
            "benchmark_digest": "b" * 64,
            "runner_config_digest": "c" * 64,
            "manifest_digest": "d" * 64,
            "key_id": "runner-key",
            "candidate_id": "candidate-a",
            "benchmark_id": "benchmark-a",
            "benchmark_version": 1,
            "runner_id": "runner-a",
            "ttl_seconds": 60,
            "now_unix": 1000,
        }
        values.update(overrides)
        return self.store.issue(**values)

    def test_challenge_round_trip_persists_only_nonce_digest(self):
        challenge = self.issue()
        self.assertEqual(len(challenge.nonce), 64)
        self.assertEqual(challenge, self.store.get_challenge(nonce=challenge.nonce))
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT nonce_digest, status FROM execution_receipt_challenges"
            ).fetchone()
        self.assertEqual(row[0], __import__("hashlib").sha256(
            challenge.nonce.encode("ascii")
        ).hexdigest())
        self.assertEqual(row[1], "issued")
        self.assertNotIn(challenge.nonce, row[0])

    def test_challenge_requires_operator_pinned_key_and_bounded_ttl(self):
        with self.assertRaisesRegex(SandboxRuntimeError, "not operator-trusted"):
            self.issue(key_id="untrusted-key")
        with self.assertRaisesRegex(SandboxRuntimeError, "TTL"):
            self.issue(ttl_seconds=True)

    def test_owner_scoped_receipt_lookup_does_not_invent_receipt(self):
        challenge = self.issue()
        with self.assertRaises(KeyError):
            self.store.get_for_nonce(owner_id="owner-a", nonce=challenge.nonce)
        with self.assertRaises(KeyError):
            self.store.get_for_nonce(owner_id="owner-b", nonce=challenge.nonce)

    def test_missing_signature_verifier_fails_closed_without_consuming_challenge(self):
        challenge = self.issue()
        with self.assertRaisesRegex(SandboxRuntimeError, "signature verifier is unavailable"):
            self.store.verify_and_record(
                payload=b"untrusted",
                signature=b"untrusted",
                expected_key_id="runner-key",
                expected_nonce=challenge.nonce,
                expected_owner_id="owner-a",
                expected_experiment_id="experiment-a",
                expected_evaluation_run_id="run-a",
                expected_candidate_id="candidate-a",
                expected_candidate_digest="a" * 64,
                expected_benchmark_id="benchmark-a",
                expected_benchmark_version=1,
                expected_benchmark_digest="b" * 64,
                expected_runner_id="runner-a",
                expected_runner_config_digest="c" * 64,
                expected_manifest_digest="d" * 64,
                now_unix=1001,
            )
        with closing(sqlite3.connect(self.database)) as db:
            status = db.execute(
                "SELECT status FROM execution_receipt_challenges WHERE nonce_digest=?",
                (__import__("hashlib").sha256(challenge.nonce.encode("ascii")).hexdigest(),),
            ).fetchone()[0]
        self.assertEqual(status, "issued")


if __name__ == "__main__":
    unittest.main()
