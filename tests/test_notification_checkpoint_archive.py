"""Tests for provider-neutral immutable checkpoint archival."""
import hashlib
import json
import tempfile
from contextlib import closing
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.proactive_alerts import ProactiveAlertStore
from automation.notification_checkpoint_archive import NotificationReconciliationCheckpointArchiver
from automation.recovery_rehearsal_evidence import VerifiedRecoveryRehearsalEvidence


class MemoryImmutableArchive:
    supports_immutable_retention = True

    def __init__(self):
        self.objects = {}

    def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
        if object_key in self.objects:
            raise ValueError("object_already_exists")
        if hashlib.sha256(content).hexdigest() != content_sha256:
            raise ValueError("digest_invalid")
        version = "version-1"
        self.objects[object_key] = (version, content, retention_until)
        now = datetime.now(timezone.utc).isoformat()
        return {
            "object_key": object_key, "version_id": version,
            "content_sha256": content_sha256,
            "retention_until": retention_until.isoformat(), "archived_at": now,
        }

    def get(self, *, object_key, version_id):
        version, content, _ = self.objects[object_key]
        if version != version_id:
            raise ValueError("version_not_found")
        return content


class CheckpointArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ProactiveAlertStore(Path(self.tmp.name) / "alerts.sqlite")
        self.archive = MemoryImmutableArchive()
        self.key = b"yuki-checkpoint-archive-test-signing-key-32-bytes"
        self.archiver = NotificationReconciliationCheckpointArchiver(
            store=self.store, archive=self.archive, signing_key=self.key,
            key_id="test-key-v1", retention_days=90,
        )

    def test_archive_writes_immutable_object_and_verifies_readback(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        receipt = self.archiver.archive_checkpoint(now=now)
        self.assertEqual(receipt["verification"], "readback_and_local_prefix_verified")
        self.assertEqual(receipt["checkpoint_sequence"], 0)
        self.assertEqual(len(self.archive.objects), 1)
        stored = next(iter(self.archive.objects.values()))
        self.assertGreaterEqual(stored[2], now + timedelta(days=90))
        with self.assertRaisesRegex(ValueError, "object_already_exists"):
            self.archive.put_immutable(
                object_key=receipt["object_key"], content=b"overwrite",
                retention_until=now + timedelta(days=90),
                content_sha256=hashlib.sha256(b"overwrite").hexdigest(), metadata={},
            )


    def test_restore_verification_checks_receipt_and_exact_object(self):
        receipt = self.archiver.archive_checkpoint()
        result = self.archiver.verify_archived_checkpoint(receipt)
        self.assertTrue(result["valid"])
        self.assertEqual(result["checkpoint_sequence"], 0)
        self.assertTrue(result["checkpoint_is_current_head"])
        altered = dict(receipt)
        altered["checkpoint_head_hash"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "head_hash_mismatch"):
            self.archiver.verify_archived_checkpoint(altered)
        altered = dict(receipt)
        altered["content_sha256"] = "a" * 64
        with self.assertRaisesRegex(ValueError, "digest_mismatch"):
            self.archiver.verify_archived_checkpoint(altered)

    def test_restore_verification_rejects_wrong_signing_key(self):
        receipt = self.archiver.archive_checkpoint()
        wrong = NotificationReconciliationCheckpointArchiver(
            store=self.store, archive=self.archive,
            signing_key=b"wrong-checkpoint-signing-key-material-32-bytes",
            key_id="test-key-v1",
        )
        result = wrong.verify_archived_checkpoint(receipt)
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"], "checkpoint_signature_invalid")


    def test_recovery_assessment_selects_verified_candidate_without_mutation(self):
        receipt = self.archiver.archive_checkpoint()
        before = self.store.verify_notification_reconciliation_chain()
        result = self.archiver.assess_recovery_candidates([receipt])
        after = self.store.verify_notification_reconciliation_chain()
        self.assertTrue(result["read_only"])
        self.assertFalse(result["automatic_restore_performed"])
        self.assertEqual(result["recommendation"], "candidate_matches_current_local_head")
        self.assertEqual(result["candidate"]["checkpoint_sequence"], 0)
        self.assertEqual(result["authenticated_checkpoints"], 1)
        self.assertEqual(before, after)

    def test_recovery_assessment_rejects_unbounded_candidate_batch(self):
        with self.assertRaisesRegex(ValueError, "1_to_25"):
            self.archiver.assess_recovery_candidates([])
        with self.assertRaisesRegex(ValueError, "1_to_25"):
            self.archiver.assess_recovery_candidates([{}] * 26)

    def test_rejects_adapter_without_immutable_retention(self):
        class WeakArchive:
            supports_immutable_retention = False
        with self.assertRaisesRegex(ValueError, "immutable_retention"):
            NotificationReconciliationCheckpointArchiver(
                store=self.store, archive=WeakArchive(), signing_key=self.key,
                key_id="test-key-v1",
            )

    def test_readback_tampering_is_detected(self):
        class TamperingArchive(MemoryImmutableArchive):
            def get(self, *, object_key, version_id):
                return b"tampered"
        archiver = NotificationReconciliationCheckpointArchiver(
            store=self.store, archive=TamperingArchive(), signing_key=self.key,
            key_id="test-key-v1",
        )
        with self.assertRaisesRegex(ValueError, "readback_digest_mismatch"):
            archiver.archive_checkpoint()

    def test_rejects_short_retention_receipt(self):
        class ShortRetentionArchive(MemoryImmutableArchive):
            def put_immutable(self, **kwargs):
                result = super().put_immutable(**kwargs)
                result["retention_until"] = datetime.now(timezone.utc).isoformat()
                return result
        archiver = NotificationReconciliationCheckpointArchiver(
            store=self.store, archive=ShortRetentionArchive(), signing_key=self.key,
            key_id="test-key-v1",
        )
        with self.assertRaisesRegex(ValueError, "retention_shorter"):
            archiver.archive_checkpoint()


    def test_recovery_operator_review_is_append_only_and_never_restores(self):
        receipt = self.archiver.archive_checkpoint()
        assessment = self.archiver.assess_recovery_candidates([receipt])
        review = self.store.record_checkpoint_recovery_review(
            actor_id="operator-1", decision="approved_for_manual_recovery",
            evidence_ref="incident/REC-1042", assessment=assessment,
        )
        self.assertEqual(review["decision"], "approved_for_manual_recovery")
        self.assertFalse(review["automatic_restore_performed"])
        rows = self.store.list_checkpoint_recovery_reviews()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["assessment_sha256"], review["assessment_sha256"])
        import sqlite3
        with closing(self.store._connect()) as db, db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "UPDATE proactive_checkpoint_recovery_reviews SET decision='rejected' WHERE review_id=?",
                    (review["review_id"],),
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "DELETE FROM proactive_checkpoint_recovery_reviews WHERE review_id=?",
                    (review["review_id"],),
                )
        self.assertEqual(
            self.store.verify_notification_reconciliation_chain()["verified_entries"], 0,
            "recovery reviews must remain separate from notification reconciliation chain",
        )

    def test_recovery_gate_requires_independent_operator_and_verified_rehearsal(self):
        receipt = self.archiver.archive_checkpoint()
        assessment = self.archiver.assess_recovery_candidates([receipt])
        review = self.store.record_checkpoint_recovery_review(
            actor_id="operator-one", decision="approved_for_manual_recovery",
            evidence_ref="incident/REC-3001", assessment=assessment,
        )
        evidence = VerifiedRecoveryRehearsalEvidence(
            run_id="rehearsal-run-3001", review_id=review["review_id"],
            candidate_sequence=review["candidate_sequence"],
            candidate_head_hash=review["candidate_head_hash"],
            assessment_sha256=review["assessment_sha256"],
            backup_verification_ref="backup/verified-3001",
            isolated_environment_ref="environment/isolated-3001",
            evidence_object_key="yuki/recovery-rehearsals/run-3001/evidence.json",
            evidence_version_id="version-1", evidence_sha256="d" * 64,
            signer_key_id="rehearsal-key-v1",
            completed_at=datetime.now(timezone.utc).isoformat(),
        )
        kwargs = {"review_id": review["review_id"], "verified_evidence": evidence}
        with self.assertRaisesRegex(ValueError, "independent_approver_required"):
            self.store.authorize_checkpoint_recovery_gate(approver_id="operator-one", **kwargs)
        with self.assertRaisesRegex(ValueError, "verified_rehearsal_evidence_required"):
            self.store.authorize_checkpoint_recovery_gate(
                review_id=review["review_id"], approver_id="operator-two",
                verified_evidence={"rehearsal_passed": True},
            )
        gate = self.store.authorize_checkpoint_recovery_gate(approver_id="operator-two", **kwargs)
        self.assertTrue(gate["manual_recovery_authorized"])
        self.assertFalse(gate["automatic_restore_performed"])
        self.assertEqual(gate["candidate_head_hash"], review["candidate_head_hash"])
        self.assertEqual(gate["rehearsal_run_id"], "rehearsal-run-3001")
        self.assertEqual(len(self.store.list_checkpoint_recovery_gates()), 1)
        import sqlite3
        with closing(self.store._connect()) as db, db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "UPDATE proactive_checkpoint_recovery_gates SET approver_id='operator-three' WHERE gate_id=?",
                    (gate["gate_id"],),
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "DELETE FROM proactive_checkpoint_recovery_gates WHERE gate_id=?",
                    (gate["gate_id"],),
                )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):
            self.store.authorize_checkpoint_recovery_gate(approver_id="operator-three", **kwargs)

    def test_recovery_review_rejects_unauthenticated_or_conflicted_approval(self):
        assessment = {
            "read_only": True, "automatic_restore_performed": False,
            "recommendation": "no_candidate_conflicting_signed_checkpoints",
            "conflicting_signed_sequences": [3],
            "candidate": None,
        }
        with self.assertRaisesRegex(ValueError, "unconflicted_authenticated_candidate"):
            self.store.record_checkpoint_recovery_review(
                actor_id="operator-1", decision="approved_for_manual_recovery",
                evidence_ref="incident/REC-1043", assessment=assessment,
            )
        assessment["recommendation"] = "candidate_requires_operator_review"
        assessment["candidate"] = {
            "signature_verified": False, "checkpoint_sequence": 3,
            "checkpoint_head_hash": "a" * 64,
        }
        with self.assertRaisesRegex(ValueError, "candidate_not_authenticated"):
            self.store.record_checkpoint_recovery_review(
                actor_id="operator-1", decision="deferred",
                evidence_ref="incident/REC-1044", assessment=assessment,
            )

if __name__ == "__main__":
    unittest.main()
