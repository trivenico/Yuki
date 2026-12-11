import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.sandbox_runtime import SandboxRuntimeError
from evaluation.execution_receipts import VerifiedExecutionReceipt
from evaluation.execution_receipt_store import ExecutionReceiptStore


class ExecutionReceiptStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "receipts.sqlite3"
        self.store = ExecutionReceiptStore(self.path)
        self.challenge = self.store.issue(
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
            ttl_seconds=60, now_unix=1000,
        )

    def tearDown(self):
        self.temp.cleanup()

    def receipt(self, **changes):
        values = dict(
            key_id="runner-key-1", nonce=self.challenge.nonce,
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_id="candidate-1", candidate_digest="b" * 64,
            benchmark_id="benchmark-1", benchmark_version=1,
            benchmark_digest="c" * 64, runner_id="runner-1",
            runner_version="1.0", runner_config_digest="d" * 64,
            manifest_digest="e" * 64, runtime_instance_id="runtime-1",
            status="succeeded", started_at_unix=1001, completed_at_unix=1002,
            output_digest="f" * 64, metrics_digest="1" * 64,
            payload_digest="2" * 64, signature_verified=True,
            verification_status="signature_verified",
        )
        values.update(changes)
        return VerifiedExecutionReceipt(**values)

    def test_records_receipt_and_consumes_nonce_atomically(self):
        stored = self.store.record_verified(receipt=self.receipt(), now_unix=1003)
        self.assertEqual(stored.owner_id, "owner-1")
        self.assertEqual(stored.status, "succeeded")
        self.assertTrue(self.store.has_successful_receipt(
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
        ))
        reopened = ExecutionReceiptStore(self.path)
        with self.assertRaises(SandboxRuntimeError):
            reopened.record_verified(receipt=self.receipt(), now_unix=1004)

    def test_rejects_receipt_that_does_not_match_issued_challenge(self):
        with self.assertRaises(SandboxRuntimeError):
            self.store.record_verified(
                receipt=self.receipt(candidate_digest="9" * 64), now_unix=1003,
            )
        stored = self.store.record_verified(receipt=self.receipt(), now_unix=1003)
        self.assertEqual(stored.status, "succeeded")

    def test_rejects_unverified_receipt(self):
        with self.assertRaises(SandboxRuntimeError):
            self.store.record_verified(
                receipt=self.receipt(signature_verified=False), now_unix=1003,
            )

    def test_expired_nonce_cannot_be_consumed(self):
        with self.assertRaises(SandboxRuntimeError):
            self.store.record_verified(receipt=self.receipt(), now_unix=1060)
        with self.assertRaises(SandboxRuntimeError):
            self.store.record_verified(receipt=self.receipt(), now_unix=1004)

    def test_receipt_rows_are_immutable(self):
        stored = self.store.record_verified(receipt=self.receipt(), now_unix=1003)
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

    def test_owner_scoping_and_failed_status(self):
        stored = self.store.record_verified(
            receipt=self.receipt(status="failed"), now_unix=1003,
        )
        self.assertEqual(stored.status, "failed")
        self.assertFalse(self.store.has_successful_receipt(
            owner_id="owner-1", experiment_id="experiment-1",
            candidate_digest="b" * 64, benchmark_digest="c" * 64,
            runner_config_digest="d" * 64, manifest_digest="e" * 64,
        ))
        with self.assertRaises(KeyError):
            self.store.get(owner_id="other-owner", receipt_id=stored.receipt_id)


if __name__ == "__main__":
    unittest.main()
