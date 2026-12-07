import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from automation.recovery_archive_retention import RecoveryArchiveRetentionMonitor
from automation.recovery_archive_retention_scheduler import RecoveryArchiveRetentionScheduler


class Verifier:
    def verify_archive(self, receipt):
        return {"valid": True, "retention_until": "2027-01-01T00:00:00+00:00"}


class RecoveryArchiveRetentionSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.monitor = RecoveryArchiveRetentionMonitor(
            archiver=Verifier(), database_path=str(Path(self.temp.name) / "retention.sqlite"),
        )
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        self.receipts = [{"payload": {"object_key": "archive/object", "version_id": "v1"}}]

    def test_schedule_is_disabled_by_default(self):
        self.assertFalse(self.monitor.get_scan_schedule()["enabled"])
        self.assertIsNone(self.monitor.claim_due_scan(worker_id="worker", now=self.now))

    def test_single_lease_and_completion_schedule_next_interval(self):
        self.monitor.configure_scan_schedule(enabled=True, interval_seconds=600, now=self.now)
        lease = self.monitor.claim_due_scan(worker_id="worker-a", now=self.now)
        self.assertIsNotNone(lease)
        self.assertIsNone(self.monitor.claim_due_scan(worker_id="worker-b", now=self.now))
        schedule = self.monitor.complete_scan(lease_token=lease["lease_token"], now=self.now)
        self.assertEqual(schedule["next_run_at"], (self.now + timedelta(seconds=600)).isoformat())
        self.assertEqual(schedule["consecutive_failures"], 0)

    def test_expired_lease_can_be_reclaimed_without_duplicate_alerts(self):
        self.monitor.configure_scan_schedule(enabled=True, now=self.now)
        first = self.monitor.claim_due_scan(worker_id="worker-a", now=self.now, lease_seconds=30)
        second = self.monitor.claim_due_scan(worker_id="worker-b", now=self.now + timedelta(seconds=31))
        self.assertNotEqual(first["lease_token"], second["lease_token"])
        with self.assertRaises(RuntimeError):
            self.monitor.complete_scan(lease_token=first["lease_token"], now=self.now + timedelta(seconds=32))
        self.monitor.complete_scan(lease_token=second["lease_token"], now=self.now + timedelta(seconds=32))

    def test_failure_uses_bounded_exponential_backoff(self):
        self.monitor.configure_scan_schedule(enabled=True, interval_seconds=3600, now=self.now)
        lease = self.monitor.claim_due_scan(worker_id="worker", now=self.now)
        schedule = self.monitor.fail_scan(lease_token=lease["lease_token"], now=self.now)
        self.assertEqual(schedule["consecutive_failures"], 1)
        self.assertEqual(schedule["next_run_at"], (self.now + timedelta(seconds=60)).isoformat())

    def test_worker_runs_bounded_scan_and_reports_health(self):
        self.monitor.configure_scan_schedule(enabled=True, interval_seconds=600, now=self.now)
        worker = RecoveryArchiveRetentionScheduler(
            monitor=self.monitor, receipts_provider=lambda: self.receipts, worker_id="retention-1",
        )
        result = worker.run_once(now=self.now)
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(worker.health()["completed_cycles"], 1)
        self.assertEqual(worker.run_once(now=self.now), {"state": "not_due"})

    def test_scheduler_uses_provider_inventory_without_receipts_callback(self):
        class InventoryVerifier(Verifier):
            def __init__(self):
                self.calls = []
            def discover_archive_receipts(self, *, limit, cursor=None):
                self.calls.append(cursor)
                if cursor is None:
                    return {"receipts": [self_receipt], "next_cursor": "page-2"}
                return {"receipts": [self_receipt], "next_cursor": None}
        self_receipt = {"payload": {"object_key": "archive/object", "version_id": "v1"}}
        inventory = InventoryVerifier()
        self.monitor.archiver = inventory
        self.monitor.configure_scan_schedule(enabled=True, interval_seconds=600, now=self.now)
        worker = RecoveryArchiveRetentionScheduler(monitor=self.monitor, worker_id="inventory-worker",
                                                    inventory_page_size=1, max_inventory_items=10)
        result = worker.run_once(now=self.now)
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["scanned"], 2)
        self.assertEqual(inventory.calls, [None, "page-2"])

    def test_scheduler_inventory_cursor_cycle_fails_closed(self):
        class CyclicInventory(Verifier):
            def discover_archive_receipts(self, *, limit, cursor=None):
                return {"receipts": [self_receipt], "next_cursor": "same"}
        self_receipt = {"payload": {"object_key": "archive/object", "version_id": "v1"}}
        self.monitor.archiver = CyclicInventory()
        self.monitor.configure_scan_schedule(enabled=True, now=self.now)
        worker = RecoveryArchiveRetentionScheduler(monitor=self.monitor, worker_id="inventory-worker",
                                                    inventory_page_size=1, max_inventory_items=10)
        result = worker.run_once(now=self.now)
        self.assertEqual(result["state"], "retry_scheduled")
        self.assertEqual(result["error_code"], "ValueError")

    def test_provider_failure_schedules_retry(self):
        self.monitor.configure_scan_schedule(enabled=True, interval_seconds=3600, now=self.now)
        def unavailable():
            raise OSError("provider unavailable")
        worker = RecoveryArchiveRetentionScheduler(
            monitor=self.monitor, receipts_provider=unavailable, worker_id="retention-1",
        )
        result = worker.run_once(now=self.now)
        self.assertEqual(result["state"], "retry_scheduled")
        self.assertEqual(result["error_code"], "OSError")
        self.assertEqual(worker.health()["status"], "degraded")
        self.assertEqual(self.monitor.get_scan_schedule()["consecutive_failures"], 1)

    def test_scheduler_rejects_invalid_provider_and_intervals(self):
        with self.assertRaises(TypeError):
            RecoveryArchiveRetentionScheduler(monitor=self.monitor, receipts_provider=42, worker_id="worker")
        with self.assertRaises(ValueError):
            RecoveryArchiveRetentionScheduler(monitor=self.monitor, receipts_provider=lambda: [],
                                               worker_id="worker", poll_interval_seconds=0)


if __name__ == "__main__":
    unittest.main()
