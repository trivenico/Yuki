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
        self.metadata = {}

    def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
        if object_key in self.objects:
            raise ValueError("immutable_object_exists")
        if hashlib.sha256(content).hexdigest() != content_sha256:
            raise ValueError("digest_mismatch")
        version = "v1"
        self.objects[(object_key, version)] = (content, retention_until)
        self.metadata[(object_key, version)] = dict(metadata)
        return {"object_key": object_key, "version_id": version,
                "content_sha256": content_sha256, "retention_until": retention_until.isoformat(),
                "archived_at": datetime.now(timezone.utc).isoformat()}

    def list_versions(self, *, prefix, limit, cursor=None):
        entries = [
            {"object_key": key, "version_id": version, "metadata": self.metadata[(key, version)]}
            for key, version in sorted(self.objects) if key.startswith(prefix)
        ]
        offset = int(cursor or "0")
        page = entries[offset:offset + limit]
        next_cursor = str(offset + len(page)) if offset + len(page) < len(entries) else None
        return {"items": page, "next_cursor": next_cursor}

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

    def test_provider_inventory_discovers_and_reconstructs_exact_signed_versions(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self._insert_inventory_record("inventory-a", "2026-12-07T10:00:00+00:00")
        self._insert_inventory_record("inventory-b", "2026-12-07T11:00:00+00:00")
        first = self.archiver.archive_prepared_evidence(limit=1, now=now)
        second = self.archiver.archive_prepared_evidence(limit=1, after=first["payload"]["next_cursor"], now=now + timedelta(minutes=1))
        page = self.archiver.discover_archive_receipts(limit=1)
        self.assertEqual(page["count"], 1)
        self.assertIsNotNone(page["next_cursor"])
        self.assertTrue(self.archiver.verify_archive(page["receipts"][0])["valid"])
        next_page = self.archiver.discover_archive_receipts(limit=1, cursor=page["next_cursor"])
        self.assertEqual(next_page["count"], 1)
        self.assertTrue(self.archiver.verify_archive(next_page["receipts"][0])["valid"])
        self.assertEqual({first["payload"]["version_id"], second["payload"]["version_id"]},
                         {page["receipts"][0]["payload"]["version_id"], next_page["receipts"][0]["payload"]["version_id"]})

    def test_provider_inventory_rejects_duplicate_exact_version_and_cursor_loop(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self._insert_inventory_record("duplicate-inventory", "2026-12-07T10:00:00+00:00")
        self.archiver.archive_prepared_evidence(now=now)
        original = self.archive.list_versions
        def duplicate_listing(*, prefix, limit, cursor=None):
            page = original(prefix=prefix, limit=limit, cursor=cursor)
            if page["items"]:
                page["items"] = [page["items"][0], page["items"][0]]
            return page
        self.archive.list_versions = duplicate_listing
        with self.assertRaisesRegex(ValueError, "duplicate_version"):
            self.archiver.discover_archive_receipts(limit=2)
        self.archive.list_versions = lambda **kwargs: {"items": [], "next_cursor": kwargs["cursor"]}
        with self.assertRaisesRegex(ValueError, "cursor_cycle"):
            self.archiver.discover_archive_receipts(limit=2, cursor="opaque-cursor")

    def test_provider_inventory_rejects_metadata_that_does_not_match_content_address(self):
        now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self._insert_inventory_record("tamper-run", "2026-12-07T10:00:00+00:00")
        receipt = self.archiver.archive_prepared_evidence(now=now)
        identity = (receipt["payload"]["object_key"], receipt["payload"]["version_id"])
        self.archive.metadata[identity]["content_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.archiver.discover_archive_receipts(limit=1)

    def test_provider_inventory_rejects_unbounded_or_malformed_pages(self):
        with self.assertRaises(ValueError):
            self.archiver.discover_archive_receipts(limit=501)
        self.archive.list_versions = lambda **kwargs: {"items": [{}] * 501, "next_cursor": None}
        with self.assertRaises(ValueError):
            self.archiver.discover_archive_receipts(limit=500)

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

    def test_archive_contains_token_free_prepared_evidence_and_verifies_records(self):
        from automation.recovery_sandbox_termination import VerifiedSandboxTermination
        lease = self.store.acquire(worker_host_id="worker-a", run_id="run-archive")
        self.store.quarantine(lease_token=lease["lease_token"])
        token_hash = hashlib.sha256(lease["lease_token"].encode()).hexdigest()
        payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": "supervisor-key",
            "worker_host_id": "worker-a", "lease_token_sha256": token_hash,
            "run_id": "run-archive", "evidence_ref": "host/evidence/run-archive",
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "no_matching_processes": True, "no_matching_containers": True,
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        receipt = {"payload": payload, "signature": "signed-by-supervisor"}
        verified = VerifiedSandboxTermination(
            worker_host_id="worker-a", lease_token_sha256=token_hash,
            run_id="run-archive", evidence_ref=payload["evidence_ref"],
            observed_at=payload["observed_at"], receipt_sha256=digest,
        )
        self.store.persist_prepared_recovery(termination_evidence=verified, receipt=receipt)
        archived = self.archiver.archive_prepared_evidence()
        result = self.archiver.verify_archive(archived)
        self.assertTrue(result["valid"])
        raw = next(iter(self.archive.objects.values()))[0]
        self.assertNotIn(lease["lease_token"].encode(), raw)
        self.assertIn(b"run-archive", raw)
        self.assertEqual(result["record_count"], 1)

    def _insert_inventory_record(self, run_id, persisted_at):
        payload = {"run_id": run_id, "worker_host_id": "worker-a"}
        receipt = {"payload": payload, "signature": "test-signature"}
        receipt_json = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        receipt_sha = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        with self.store._connect() as db:
            db.execute(
                "INSERT INTO recovery_execution_prepared_evidence "
                "(run_id,worker_host_id,lease_token_sha256,receipt_json,receipt_sha256,evidence_ref,observed_at,persisted_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (run_id, "worker-a", "a" * 64, receipt_json, receipt_sha,
                 "evidence/" + run_id, persisted_at, persisted_at),
            )

    def test_archive_pages_cover_local_inventory_without_gaps(self):
        self._insert_inventory_record("run-a", "2026-12-07T10:00:00+00:00")
        self._insert_inventory_record("run-b", "2026-12-07T11:00:00+00:00")
        first = self.archiver.archive_prepared_evidence(limit=1)
        self.assertTrue(first["payload"]["has_more"])
        cursor = first["payload"]["next_cursor"]
        second = self.archiver.archive_prepared_evidence(limit=1, after=cursor)
        self.assertFalse(second["payload"]["has_more"])
        assessment = self.archiver.assess_archives([first, second])
        self.assertTrue(assessment["coverage_complete"])
        self.assertEqual(assessment["missing_run_ids"], [])
        self.assertEqual(assessment["covered_record_count"], 2)
        self.assertEqual(assessment["pagination_gaps"], [])

    def test_inventory_reports_missing_archive_batches(self):
        self._insert_inventory_record("run-a", "2026-12-07T10:00:00+00:00")
        self._insert_inventory_record("run-b", "2026-12-07T11:00:00+00:00")
        first = self.archiver.archive_prepared_evidence(limit=1)
        assessment = self.archiver.assess_archives([first])
        self.assertFalse(assessment["coverage_complete"])
        self.assertEqual(assessment["recommendation"], "archive_coverage_incomplete")
        self.assertEqual(assessment["missing_run_ids"], ["run-b"])
        self.assertIn("archive_page_sequence_gap", assessment["pagination_gaps"])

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

    def test_duplicate_archive_object_is_rejected_and_not_complete(self):
        receipt = self.archiver.archive_prepared_evidence()
        assessment = self.archiver.assess_archives([receipt, receipt])
        self.assertFalse(assessment["coverage_complete"])
        self.assertEqual(assessment["rejected_count"], 1)
        self.assertIn("duplicate_archive_object_version", assessment["rejected_reasons"])

    def test_assessment_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "1_to_25"):
            self.archiver.assess_archives([])


if __name__ == "__main__":
    unittest.main()
