"""Operator-reviewed Docker delivery reconciliation tests; authored, not run."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.sandbox_docker_delivery_receipts import SQLiteDockerEvidenceDeliveryReceipts
from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_docker_delivery_reconciliation import (
    SQLiteDockerDeliveryReconciliation,
)


class _Authorization:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.actions = []

    def authorize(self, *, operator_id, action):
        self.actions.append((operator_id, action))
        return self.allowed


class DockerDeliveryReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "delivery.db"
        self.receipts = SQLiteDockerEvidenceDeliveryReceipts(self.path)
        self.cert = "a" * 64
        self.delivery_id = "delivery-identifier-0001"
        self.envelope = "b" * 64
        self.receipts.begin(
            certificate_sha256=self.cert,
            delivery_id=self.delivery_id,
            envelope_sha256=self.envelope,
        )
        self.auth = _Authorization()
        self.service = SQLiteDockerDeliveryReconciliation(
            database_path=self.path, authorization=self.auth,
        )

    def test_inspection_is_bounded_and_hides_receipt_payload(self):
        records = self.service.list_unresolved(operator_id="operator-1", limit=10)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].status, "started")
        self.assertFalse(hasattr(records[0], "receipt_json"))
        self.assertEqual(self.auth.actions[-1][1], "sandbox.delivery_receipts.inspect")
        exact = self.service.get_unresolved(
            operator_id="operator-1", certificate_sha256=self.cert,
            delivery_id=self.delivery_id,
        )
        self.assertEqual(exact, records[0])

    def test_decision_is_audited_without_changing_receipt_or_accepting_challenge(self):
        record = self.service.list_unresolved(operator_id="operator-1")[0]
        event_id = self.service.record_decision(
            operator_id="operator-1", delivery=record,
            decision="keep_unresolved",
            reason="Verifier outcome remains ambiguous; retain for investigation.",
        )
        self.assertGreater(event_id, 0)
        self.assertTrue(self.service.verify_audit_chain(operator_id="operator-1"))
        self.assertEqual(self.service.list_unresolved(operator_id="operator-1")[0].status, "started")
        with sqlite3.connect(self.path) as db:
            row = db.execute(
                "SELECT status,receipt_json FROM sandbox_docker_delivery_receipts "
                "WHERE certificate_sha256=? AND delivery_id=?",
                (self.cert, self.delivery_id),
            ).fetchone()
        self.assertEqual(row, ("started", None))
        self.assertEqual(len(self.service.list_decisions(
            operator_id="operator-1", certificate_sha256=self.cert,
            delivery_id=self.delivery_id,
        )), 1)

    def test_stale_snapshot_cannot_be_used_for_decision(self):
        record = self.service.list_unresolved(operator_id="operator-1")[0]
        self.receipts.mark_unknown(
            certificate_sha256=self.cert, delivery_id=self.delivery_id,
            envelope_sha256=self.envelope,
        )
        with self.assertRaisesRegex(ValueError, "snapshot_stale"):
            self.service.record_decision(
                operator_id="operator-1", delivery=record,
                decision="recommend_retirement",
                reason="Operator confirms this identifier must remain blocked.",
            )

    def test_authorization_is_required_for_every_operation(self):
        denied = SQLiteDockerDeliveryReconciliation(
            database_path=self.path, authorization=_Authorization(False),
        )
        with self.assertRaisesRegex(PermissionError, "forbidden"):
            denied.list_unresolved(operator_id="operator-1")

    def test_audit_verification_requires_operator_authorization(self):
        denied = SQLiteDockerDeliveryReconciliation(
            database_path=self.path, authorization=_Authorization(False),
        )
        with self.assertRaisesRegex(PermissionError, "forbidden"):
            denied.verify_audit_chain(operator_id="operator-1")

    def test_verification_evidence_is_authorized_and_queryable(self):
        SandboxAttestationChallengeStore(self.path)
        self.assertIsNone(self.service.get_verification_evidence(
            operator_id="operator-1", certificate_sha256=self.cert,
            delivery_id=self.delivery_id,
        ))
        with sqlite3.connect(self.path) as db:
            db.execute("""
                INSERT INTO sandbox_docker_delivery_verifications
                (certificate_sha256,delivery_id,envelope_sha256,challenge_nonce_sha256,
                 owner_id,attempt_id,lifecycle_version,payload_sha256,consumed_at_unix)
                VALUES (?,?,?,?,?,?,?,?,?)
            """, (self.cert,self.delivery_id,self.envelope,"c"*64,
                  "owner-1","attempt-1",3,"d"*64,1700000000))
        evidence = self.service.get_verification_evidence(
            operator_id="operator-1", certificate_sha256=self.cert,
            delivery_id=self.delivery_id,
        )
        self.assertEqual(evidence["attempt_id"], "attempt-1")
        self.assertEqual(evidence["lifecycle_version"], 3)
        denied = SQLiteDockerDeliveryReconciliation(
            database_path=self.path, authorization=_Authorization(False),
        )
        with self.assertRaisesRegex(PermissionError, "forbidden"):
            denied.get_verification_evidence(
                operator_id="operator-1", certificate_sha256=self.cert,
                delivery_id=self.delivery_id,
            )

    def test_verification_evidence_records_reject_mutation(self):
        SandboxAttestationChallengeStore(self.path)
        with sqlite3.connect(self.path) as db:
            db.execute("""
                INSERT INTO sandbox_docker_delivery_verifications
                (certificate_sha256,delivery_id,envelope_sha256,challenge_nonce_sha256,
                 owner_id,attempt_id,lifecycle_version,payload_sha256,consumed_at_unix)
                VALUES (?,?,?,?,?,?,?,?,?)
            """, (self.cert,self.delivery_id,self.envelope,"c"*64,
                  "owner-1","attempt-1",3,"d"*64,1700000000))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "delivery_verification_immutable"):
                db.execute("""
                    UPDATE sandbox_docker_delivery_verifications
                    SET consumed_at_unix=1
                    WHERE certificate_sha256=? AND delivery_id=?
                """, (self.cert, self.delivery_id))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "delivery_verification_immutable"):
                db.execute("""
                    DELETE FROM sandbox_docker_delivery_verifications
                    WHERE certificate_sha256=? AND delivery_id=?
                """, (self.cert, self.delivery_id))

    def test_invalid_decision_and_short_reason_are_rejected(self):
        record = self.service.list_unresolved(operator_id="operator-1")[0]
        with self.assertRaisesRegex(ValueError, "decision_invalid"):
            self.service.record_decision(
                operator_id="operator-1", delivery=record,
                decision="accept", reason="This should never accept evidence.",
            )
        with self.assertRaisesRegex(ValueError, "reason_required"):
            self.service.record_decision(
                operator_id="operator-1", delivery=record,
                decision="keep_unresolved", reason="short",
            )
