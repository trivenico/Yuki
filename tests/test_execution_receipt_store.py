import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.sandbox_runtime import SandboxRuntimeError
from evaluation.execution_receipt_store import ExecutionReceiptStore


class ExecutionReceiptStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "receipts.sqlite3"
        self.private_key = Ed25519PrivateKey.generate()
        public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.store = ExecutionReceiptStore(
            self.path, trusted_runner_keys={"runner-key-1": public_key},
        )
        self.now = 1_800_000_000
        self.challenge = self.store.issue(
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
            key_id="runner-key-1", candidate_id="candidate-1",
            benchmark_id="benchmark-1", benchmark_version=1, runner_id="runner-1",
            ttl_seconds=60, now_unix=self.now - 5,
        )
        self.claims = {
            "schema_version": 1, "key_id": "runner-key-1",
            "nonce": self.challenge.nonce, "owner_id": "owner-1",
            "experiment_id": "experiment-1", "candidate_id": "candidate-1",
            "candidate_digest": "b" * 64, "benchmark_id": "benchmark-1",
            "benchmark_version": 1, "benchmark_digest": "c" * 64,
            "runner_id": "runner-1", "runner_version": "1.0",
            "runner_config_digest": "d" * 64, "manifest_digest": "e" * 64,
            "runtime_instance_id": "runtime-1", "status": "succeeded",
            "started_at_unix": self.now - 3, "completed_at_unix": self.now - 2,
            "output_digest": "f" * 64, "metrics_digest": "1" * 64,
        }

    def tearDown(self):
        self.temp.cleanup()

    def signed(self, **changes):
        claims = dict(self.claims, **changes)
        payload = json.dumps(
            claims, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("ascii")
        return payload, self.private_key.sign(payload)

    def record(self, payload, signature, **changes):
        expected = dict(
            expected_key_id="runner-key-1", expected_nonce=self.challenge.nonce,
            expected_owner_id="owner-1", expected_experiment_id="experiment-1",
            expected_candidate_id="candidate-1", expected_candidate_digest="b" * 64,
            expected_benchmark_id="benchmark-1", expected_benchmark_version=1,
            expected_benchmark_digest="c" * 64, expected_runner_id="runner-1",
            expected_runner_config_digest="d" * 64, expected_manifest_digest="e" * 64,
            now_unix=self.now,
        )
        expected.update(changes)
        return self.store.verify_and_record(
            payload=payload, signature=signature, **expected,
        )

    def test_verifies_raw_signature_and_consumes_nonce_atomically(self):
        payload, signature = self.signed()
        stored = self.record(payload, signature)
        self.assertEqual(stored.owner_id, "owner-1")
        self.assertEqual(stored.status, "succeeded")
        self.assertTrue(self.store.has_successful_receipt(
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
        ))
        reopened = ExecutionReceiptStore(
            self.path,
            trusted_runner_keys={"runner-key-1": self.private_key.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )},
        )
        with self.assertRaises(SandboxRuntimeError):
            reopened.verify_and_record(
                payload=payload, signature=signature,
                expected_key_id="runner-key-1", expected_nonce=self.challenge.nonce,
                expected_owner_id="owner-1", expected_experiment_id="experiment-1",
                expected_candidate_id="candidate-1", expected_candidate_digest="b" * 64,
                expected_benchmark_id="benchmark-1", expected_benchmark_version=1,
                expected_benchmark_digest="c" * 64, expected_runner_id="runner-1",
                expected_runner_config_digest="d" * 64, expected_manifest_digest="e" * 64,
                now_unix=self.now,
            )

    def test_rejects_forged_signature_and_untrusted_key_id(self):
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, b"x" * 64)
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, expected_key_id="attacker-key")

    def test_rejects_receipt_that_does_not_match_issued_challenge(self):
        payload, signature = self.signed(candidate_digest="9" * 64)
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, expected_candidate_digest="9" * 64)
        payload, signature = self.signed()
        self.assertEqual(self.record(payload, signature).status, "succeeded")

    def test_expired_nonce_cannot_be_consumed(self):
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, now_unix=self.challenge.expires_at_unix)
        with self.assertRaises(SandboxRuntimeError):
            self.record(payload, signature, now_unix=self.now)

    def test_receipt_rows_are_immutable(self):
        payload, signature = self.signed()
        stored = self.record(payload, signature)
        with sqlite3.connect(self.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE verified_execution_receipts SET status='failed' WHERE receipt_id=?",
                    (stored.receipt_id,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "DELETE FROM verified_execution_receipts WHERE receipt_id=?",
                    (stored.receipt_id,),
                )

    def test_failed_status_is_stored_but_not_counted_as_success(self):
        payload, signature = self.signed(status="failed")
        stored = self.record(payload, signature)
        self.assertEqual(stored.status, "failed")
        self.assertFalse(self.store.has_successful_receipt(
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
        ))

    def test_owner_scoping(self):
        payload, signature = self.signed()
        stored = self.record(payload, signature)
        with self.assertRaises(KeyError):
            self.store.get(owner_id="other-owner", receipt_id=stored.receipt_id)


if __name__ == "__main__":
    unittest.main()
