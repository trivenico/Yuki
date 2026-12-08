import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from automation.recovery_execution_lease import RecoveryExecutionLeaseStore
from automation.recovery_execution_archive import RecoveryEvidenceArchiver
from automation.recovery_archive_retention import RecoveryArchiveRetentionMonitor
import hashlib
from contextlib import closing

class MemoryArchive:
    supports_immutable_retention = True
    def __init__(self): self.objects = {}
    def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
        if object_key in self.objects: raise ValueError("immutable_object_exists")
        if hashlib.sha256(content).hexdigest() != content_sha256: raise ValueError("digest_mismatch")
        version = "v1"
        self.objects[(object_key, version)] = (content, retention_until)
        return {"object_key": object_key, "version_id": version, "content_sha256": content_sha256,
                "retention_until": retention_until.isoformat(), "archived_at": datetime.now(timezone.utc).isoformat()}
    def get(self, *, object_key, version_id): return self.objects[(object_key, version_id)][0]
    def get_retention_until(self, *, object_key, version_id): return self.objects[(object_key, version_id)][1]


class RecoveryArchiveRetentionTests(unittest.TestCase):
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
        self.monitor = RecoveryArchiveRetentionMonitor(
            archiver=self.archiver,
            database_path=self.temp.name + "/retention.sqlite3",
            warning_days=10,
        )
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)

    def _receipt(self):
        return self.archiver.archive_prepared_evidence(now=self.now)

    def test_warns_before_retention_expiry_and_deduplicates(self):
        self.archiver.retention_days = 5
        receipt = self._receipt()
        self.archive.objects[(receipt["payload"]["object_key"], receipt["payload"]["version_id"])] = (
            self.archive.get(object_key=receipt["payload"]["object_key"], version_id=receipt["payload"]["version_id"]),
            self.now + timedelta(days=5),
        )
        first = self.monitor.scan([receipt], now=self.now)
        second = self.monitor.scan([receipt], now=self.now)
        self.assertEqual(first["alerts_created"], 1)
        self.assertEqual(first["alerts"][0]["status"], "expiring_soon")
        self.assertEqual(second["alerts_created"], 0)
        self.assertEqual(second["already_alerted"], 1)
        self.assertFalse(first["provider_retention_modified"])

    def test_expired_retention_creates_separate_auditable_alert(self):
        self.monitor.warning_days = 40
        receipt = self._receipt()
        key = (receipt["payload"]["object_key"], receipt["payload"]["version_id"])
        content, _ = self.archive.objects[key]
        self.archive.objects[key] = (content, self.now + timedelta(days=30))
        self.monitor.scan([receipt], now=self.now)
        expired = self.monitor.scan([receipt], now=self.now + timedelta(days=31))
        self.assertEqual(expired["alerts_created"], 1)
        self.assertEqual(expired["alerts"][0]["status"], "expired")
        self.assertEqual(len(self.monitor.list_alerts()), 2)

    def test_invalid_signature_is_recorded_as_verification_failure(self):
        receipt = self._receipt()
        receipt["signature"] = "0" * 64
        result = self.monitor.scan([receipt], now=self.now)
        self.assertEqual(result["alerts_created"], 1)
        self.assertEqual(result["alerts"][0]["status"], "verification_failed")

    def test_healthy_archive_does_not_create_alert(self):
        receipt = self._receipt()
        result = self.monitor.scan([receipt], now=self.now)
        self.assertEqual(result["alerts_created"], 0)
        self.assertEqual(self.monitor.list_alerts(), [])

    def test_alert_ledger_is_append_only(self):
        receipt = self._receipt()
        key = (receipt["payload"]["object_key"], receipt["payload"]["version_id"])
        content, _ = self.archive.objects[key]
        self.archive.objects[key] = (content, self.now + timedelta(days=1))
        self.monitor.scan([receipt], now=self.now)
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            with closing(self.monitor._connect()) as db:
                db.execute("DELETE FROM recovery_archive_retention_alerts")

    def test_scan_is_bounded(self):
        with self.assertRaises(ValueError):
            self.monitor.scan([], now=self.now)
        with self.assertRaises(ValueError):
            self.monitor.list_alerts(limit=501)


if __name__ == "__main__":
    unittest.main()
