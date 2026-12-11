"""Durable evidence delivery receipt ledger tests; authored, not run."""
import tempfile
import unittest
from pathlib import Path

from core.sandbox_docker_delivery_receipts import (
    DeliveryReceiptConflict,
    SQLiteDockerEvidenceDeliveryReceipts,
)


class SQLiteDockerEvidenceDeliveryReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SQLiteDockerEvidenceDeliveryReceipts(
            Path(self.temp.name) / "receipts.db",
        )
        self.cert = "a" * 64
        self.delivery = "delivery-identifier-0001"
        self.digest = "b" * 64
        self.receipt = {
            "lifecycle_attempt_id": "attempt-1",
            "lifecycle_version": 4,
            "payload_digest": "c" * 64,
        }

    def test_exact_retry_returns_durable_accepted_receipt(self):
        first = self.store.begin(
            certificate_sha256=self.cert, delivery_id=self.delivery,
            envelope_sha256=self.digest,
        )
        self.assertEqual(first.status, "started")
        self.store.finish(
            certificate_sha256=self.cert, delivery_id=self.delivery,
            envelope_sha256=self.digest, receipt=self.receipt,
        )
        retry = self.store.begin(
            certificate_sha256=self.cert, delivery_id=self.delivery,
            envelope_sha256=self.digest,
        )
        self.assertEqual(retry.status, "accepted")
        self.assertIn('"lifecycle_attempt_id":"attempt-1"', retry.receipt_json)

    def test_changed_envelope_cannot_reuse_delivery_id(self):
        self.store.begin(
            certificate_sha256=self.cert, delivery_id=self.delivery,
            envelope_sha256=self.digest,
        )
        with self.assertRaisesRegex(DeliveryReceiptConflict, "different_envelope"):
            self.store.begin(
                certificate_sha256=self.cert, delivery_id=self.delivery,
                envelope_sha256="d" * 64,
            )

    def test_unresolved_started_receipt_is_never_automatically_retried(self):
        self.store.begin(
            certificate_sha256=self.cert, delivery_id=self.delivery,
            envelope_sha256=self.digest,
        )
        with self.assertRaisesRegex(DeliveryReceiptConflict, "unresolved"):
            self.store.begin(
                certificate_sha256=self.cert, delivery_id=self.delivery,
                envelope_sha256=self.digest,
            )

    def test_unknown_receipt_remains_unresolved(self):
        self.store.begin(
            certificate_sha256=self.cert, delivery_id=self.delivery,
            envelope_sha256=self.digest,
        )
        self.store.mark_unknown(
            certificate_sha256=self.cert, delivery_id=self.delivery,
            envelope_sha256=self.digest,
        )
        with self.assertRaisesRegex(DeliveryReceiptConflict, "unresolved"):
            self.store.begin(
                certificate_sha256=self.cert, delivery_id=self.delivery,
                envelope_sha256=self.digest,
            )
