import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.incident_intelligence import IncidentIntelligenceStore
from core.resilience import HealthReport, HealthResult


class IncidentIntelligenceTests(unittest.TestCase):
    def report(self, name, status, detail="sensitive diagnostic that must not be stored"):
        return HealthReport(
            status="healthy" if status == "healthy" else "unhealthy",
            checked_at="2026-12-07T00:00:00+00:00",
            checks=(HealthResult(name, status, detail, 1),),
        )

    def test_repeated_failure_increments_same_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            store.observe(self.report("provider_ready", "unhealthy"))
            store.observe(self.report("provider_ready", "unhealthy"))
            recent = store.recent()
            self.assertEqual(len(recent), 1)
            self.assertEqual(recent[0]["occurrence_count"], 2)
            self.assertTrue(recent[0]["active"])
            self.assertEqual(store.summary()["observations"], 2)

    def test_healthy_observation_resolves_active_incident(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            store.observe(self.report("database_ready", "error"))
            result = store.observe(self.report("database_ready", "healthy"))
            self.assertEqual(result["incidents_resolved"], 1)
            incident = store.recent()[0]
            self.assertFalse(incident["active"])
            self.assertEqual(incident["last_status"], "healthy")
            self.assertEqual(incident["resolution_count"], 1)

    def test_new_failure_after_resolution_reactivates_fingerprint(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            store.observe(self.report("worker_ready", "unhealthy"))
            store.observe(self.report("worker_ready", "healthy"))
            store.observe(self.report("worker_ready", "unhealthy"))
            incident = store.recent()[0]
            self.assertTrue(incident["active"])
            self.assertEqual(incident["occurrence_count"], 2)
            self.assertEqual(incident["resolution_count"], 1)

    def test_only_check_identity_and_status_are_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            store.observe(self.report("provider_ready", "error", "token=secret-value"))
            self.assertNotIn("secret-value", repr(store.recent()))
            self.assertNotIn("token=", repr(store.recent()))

    def test_invalid_limit_and_report_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            with self.assertRaises(ValueError):
                store.recent(0)
            with self.assertRaises(TypeError):
                store.observe({"checks": []})

    def test_incident_capacity_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3", max_incidents=100)
            for index in range(105):
                store.observe(self.report(f"check_{index}", "unhealthy"))
            self.assertLessEqual(store.summary()["incident_fingerprints"], 100)


    def test_trend_compares_adjacent_failure_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            now = datetime.now(timezone.utc)
            for index in range(4):
                store.observe(self.report("provider_ready", "unhealthy"), observed_at=now - timedelta(minutes=90, seconds=index))
            for index in range(6):
                store.observe(self.report("provider_ready", "unhealthy"), observed_at=now - timedelta(minutes=30, seconds=index))
            trend, = store.trend(window_seconds=3600)
            self.assertEqual(trend["current_window_failures"], 6)
            self.assertEqual(trend["previous_window_failures"], 4)
            self.assertEqual(trend["trend"], "increasing")

    def test_trend_rejects_naive_timestamp_and_invalid_window(self):
        with tempfile.TemporaryDirectory() as directory:
            store = IncidentIntelligenceStore(Path(directory) / "incidents.sqlite3")
            with self.assertRaises(ValueError):
                store.observe(self.report("ready", "error"), observed_at=datetime.now())
            with self.assertRaises(ValueError):
                store.trend(window_seconds=1)


if __name__ == "__main__":
    unittest.main()
