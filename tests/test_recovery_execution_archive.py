"""Tests for signed immutable recovery execution evidence archives."""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from automation.recovery_execution_lease import RecoveryExecutionLeaseStore
from automation.recovery_execution_archive import RecoveryEvidenceArchiver


class MemoryArchive:
    supports_immutable_retention = True

    def __init__(self):
        self.objects = {}

    def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
        if object_key in self.objects:
            raise ValueError("immutable_object_exists")
        if hashlib.sha256(content).hexdigest() != content_sha256:
            raise ValueError("digest_mismatch")
        version = "v1"
        self.objects[(object_key, version)] = (content, retention_until)
        return {"object_key": object_key, "version_id": version,
                "content_sha256": content_sha256, "retention_until": retention_until.isoformat(),
                "archived_at": datetime.now(timezone.utc).isoformat()}

    def get(self, *, object_key, version_id):
        return self.objects[(object_key, version_id)][0]

    def get_retention_until(self, *, object_key, version_id):
        return self.objects[(object_key, version_id)][1]


class RecoveryEvidenceArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = RecoveryExecutionLeaseStore(self.temp.name + "/lease.sqlite3")
        self.archive = MemoryArchive()
        self.archiver = RecoveryEvidenceArchiver(
            store=self.store, archive=self.archive,
            signing_key=b"recovery-archive-test-signing-key-material-32",
            key_id="recovery-key-v1", retention_days=30,
        )

    def test_empty_archive_roundtrip_and_read_only_assessment(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        receipt = self.archiver.archive_prepared_evidence(now=now)
        verified = self.archiver.verify_archive(receipt)
        self.assertTrue(verified["valid"])
        self.assertFalse(verified["automatic_restore_performed"])
        assessment = self.archiver.assess_archives([receipt])
        self.assertTrue(assessment["read_only"])
        self.assertFalse(assessment["automatic_restore_performed"])
        self.assertEqual(assessment["candidate_count"], 1)

    def test_receipt_signature_and_object_bytes_are_verified(self):
        receipt = self.archiver.archive_prepared_evidence()
        tampered = json.loads(json.dumps(receipt))
        tampered["payload"]["version_id"] = "other-version"
        self.assertFalse(self.archiver.verify_archive(tampered)["valid"])
        key, value = next(iter(self.archive.objects.items()))
        self.archive.objects[key] = (b"tampered", value[1])
        self.assertEqual(self.archiver.verify_archive(receipt)["reason"], "archive_object_digest_mismatch")

    def test_provider_retention_is_checked_against_signed_receipt(self):
        receipt = self.archiver.archive_prepared_evidence()
        key, value = next(iter(self.archive.objects.items()))
        self.archive.objects[key] = (value[0], datetime.now(timezone.utc) - timedelta(days=1))
        self.assertEqual(self.archiver.verify_archive(receipt)["reason"], "archive_retention_metadata_mismatch")

    def test_wrong_key_is_rejected(self):
        receipt = self.archiver.archive_prepared_evidence()
        other = RecoveryEvidenceArchiver(
            store=self.store, archive=self.archive,
            signing_key=b"different-recovery-archive-key-material-32bytes",
            key_id="recovery-key-v1",
        )
        self.assertFalse(other.verify_archive(receipt)["valid"])

    def test_assessment_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "1_to_25"):
            self.archiver.assess_archives([])


if __name__ == "__main__":
    unittest.main()
