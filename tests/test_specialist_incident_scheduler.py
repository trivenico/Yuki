import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.specialist_incident_scheduler import SpecialistIncidentSchedulerWorker


class SpecialistIncidentSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SpecialistToolAuditStore(
            str(Path(self.tmp.name) / "audit.sqlite3")
        )
        self.now = datetime(2026, 12, 7, 8, tzinfo=timezone.utc)
        self.store.configure_incident_scan_schedule(
            enabled=True, interval_seconds=3600, now=self.now,
        )
        self.worker = SpecialistIncidentSchedulerWorker(
            self.store, worker_id="incident-scan-worker",
        )

    def test_worker_runs_due_scan_and_persists_next_run(self):
        result = self.worker.run_once(now=self.now)
        self.assertEqual(result.state, "completed")
        schedule = self.store.get_incident_scan_schedule()
        self.assertEqual(schedule["last_run_at"], self.now.isoformat())
        self.assertEqual(schedule["next_run_at"],
                         datetime(2026, 12, 7, 9, tzinfo=timezone.utc).isoformat())
        self.assertEqual(self.worker.health["completed_cycles"], 1)
        self.assertEqual(self.worker.run_once(now=self.now).state, "not_due")

    def test_worker_records_failure_and_schedules_retry(self):
        def fail():
            raise RuntimeError("provider payload must not escape")
        self.store.evaluate_reliability_incidents = fail
        result = self.worker.run_once(now=self.now)
        self.assertEqual(result.state, "retry_scheduled")
        schedule = self.store.get_incident_scan_schedule()
        self.assertEqual(schedule["consecutive_failures"], 1)
        self.assertEqual(schedule["next_run_at"],
                         datetime(2026, 12, 7, 8, 1, tzinfo=timezone.utc).isoformat())
        self.assertEqual(self.worker.health["last_error_code"], "RuntimeError")

    def test_worker_requires_valid_store_and_worker_id(self):
        with self.assertRaises(TypeError):
            SpecialistIncidentSchedulerWorker(object(), worker_id="x")
        with self.assertRaises(ValueError):
            SpecialistIncidentSchedulerWorker(self.store, worker_id=" ")


if __name__ == "__main__":
    unittest.main()
