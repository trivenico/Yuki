"""Tests for independently signed and archived recovery rehearsal evidence."""
import hashlib
import hmac
import json
import unittest
from datetime import datetime, timedelta, timezone

from automation.recovery_rehearsal_evidence import RecoveryRehearsalEvidenceVerifier


class MemoryArchive:
    supports_immutable_retention = True

    def __init__(self):
        self.objects = {}

    def get(self, *, object_key, version_id):
        version, content, retention = self.objects[object_key]
        if version != version_id:
            raise ValueError("version_not_found")
        return content

    def get_retention_until(self, *, object_key, version_id):
        version, content, retention = self.objects[object_key]
        if version != version_id:
            raise ValueError("version_not_found")
        return retention


class RecoveryRehearsalEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.key = b"yuki-rehearsal-evidence-test-key-material-32-bytes"
        self.archive = MemoryArchive()
        self.verifier = RecoveryRehearsalEvidenceVerifier(
            archive=self.archive, signing_keys={"rehearsal-v1": self.key},
            minimum_retention_days=30,
        )
        self.review = {
            "review_id": "review-123", "decision": "approved_for_manual_recovery",
            "candidate_sequence": 7, "candidate_head_hash": "a" * 64,
            "assessment_sha256": "b" * 64,
        }
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self.receipt = self._store_evidence()

    def _store_evidence(self, **changes):
        payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": "rehearsal-v1",
            "run_id": "run-123", "review_id": self.review["review_id"],
            "candidate_sequence": 7, "candidate_head_hash": "a" * 64,
            "assessment_sha256": "b" * 64,
            "backup_verification_ref": "backup/verified-123",
            "backup_verification_sha256": "e" * 64,
            "isolated_environment_ref": "environment/isolated-123",
            "started_at": "2026-12-07T10:00:00+00:00",
            "completed_at": "2026-12-07T11:00:00+00:00",
            "result": "PASS", "validation_sha256": "c" * 64,
        }
        payload.update(changes)
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        envelope = {"payload": payload, "signature": hmac.new(self.key, canonical, hashlib.sha256).hexdigest()}
        raw = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode()
        key = "yuki/recovery-rehearsals/run-123/evidence.json"
        retention = (self.now + timedelta(days=90)).isoformat()
        self.archive.objects[key] = ("version-1", raw, retention)
        return {
            "object_key": key, "version_id": "version-1",
            "content_sha256": hashlib.sha256(raw).hexdigest(),
            "retention_until": retention,
        }

    def test_verifies_signed_immutable_evidence_bound_to_review(self):
        result = self.verifier.verify(receipt=self.receipt, review=self.review, now=self.now)
        self.assertEqual(result.run_id, "run-123")
        self.assertEqual(result.review_id, self.review["review_id"])
        self.assertEqual(result.candidate_sequence, 7)
        self.assertEqual(result.signer_key_id, "rehearsal-v1")

    def test_rejects_tampered_object_and_wrong_review(self):
        raw = self.archive.objects[self.receipt["object_key"]][1] + b"tamper"
        self.archive.objects[self.receipt["object_key"]] = ("version-1", raw, self.receipt["retention_until"])
        with self.assertRaisesRegex(ValueError, "readback_digest_mismatch"):
            self.verifier.verify(receipt=self.receipt, review=self.review, now=self.now)
        self.receipt = self._store_evidence()
        with self.assertRaisesRegex(ValueError, "review_binding_mismatch"):
            self.verifier.verify(
                receipt=self.receipt, review={**self.review, "review_id": "other-review"}, now=self.now,
            )

    def test_rejects_candidate_mismatch_untrusted_signer_and_failed_rehearsal(self):
        self.receipt = self._store_evidence(candidate_sequence=8)
        with self.assertRaisesRegex(ValueError, "candidate_sequence_mismatch"):
            self.verifier.verify(receipt=self.receipt, review=self.review, now=self.now)
        self.receipt = self._store_evidence(key_id="unknown")
        with self.assertRaisesRegex(ValueError, "signer_untrusted"):
            self.verifier.verify(receipt=self.receipt, review=self.review, now=self.now)
        self.receipt = self._store_evidence(result="FAIL")
        with self.assertRaisesRegex(ValueError, "did_not_pass"):
            self.verifier.verify(receipt=self.receipt, review=self.review, now=self.now)

    def test_rejects_forged_and_insufficient_provider_retention_and_unapproved_review(self):
        self.receipt["retention_until"] = (self.now + timedelta(days=2)).isoformat()
        with self.assertRaisesRegex(ValueError, "retention_receipt_mismatch"):
            self.verifier.verify(receipt=self.receipt, review=self.review, now=self.now)
        self.receipt = self._store_evidence()
        key = self.receipt["object_key"]
        version, content, _ = self.archive.objects[key]
        short_retention = (self.now + timedelta(days=2)).isoformat()
        self.archive.objects[key] = (version, content, short_retention)
        self.receipt["retention_until"] = short_retention
        with self.assertRaisesRegex(ValueError, "retention_insufficient"):
            self.verifier.verify(receipt=self.receipt, review=self.review, now=self.now)
        self.receipt = self._store_evidence()
        with self.assertRaisesRegex(ValueError, "review_not_approved"):
            self.verifier.verify(
                receipt=self.receipt, review={**self.review, "decision": "deferred"}, now=self.now,
            )


if __name__ == "__main__":
    unittest.main()
