import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from automation.recurring_scheduler import SchedulerHealth
from automation.recurring_scheduler_health import read_health_snapshot, write_health_snapshot


class RecurringSchedulerHealthTests(unittest.TestCase):
    def test_atomic_snapshot_round_trip_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "health.json"
            health = SchedulerHealth("healthy", "worker-a", 4, 3, 0, None, None, None, None)
            write_health_snapshot(path, health)
            result = read_health_snapshot(path)
            self.assertEqual(result["worker_id"], "worker-a")
            self.assertEqual(result["status"], "healthy")
            self.assertEqual(result["cycles"], 4)
            self.assertLessEqual(path.stat().st_mode & 0o777, 0o600)

    def test_stale_heartbeat_is_reported_as_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "health.json"
            write_health_snapshot(path, SchedulerHealth("healthy", "worker-a", 1, 0, 0, None, None, None, None))
            old = datetime.now(timezone.utc) + timedelta(seconds=1)
            result = read_health_snapshot(path, stale_after_seconds=0.001, now=old)
            self.assertEqual(result["status"], "stale")

    def test_missing_snapshot_returns_none(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(read_health_snapshot(Path(directory) / "missing.json"))

    def test_rejects_symlink_snapshot(self):
        if os.name != "posix":
            self.skipTest("O_NOFOLLOW is POSIX-specific")
        with tempfile.TemporaryDirectory() as directory:
            real = Path(directory) / "real.json"
            link = Path(directory) / "health.json"
            real.write_text("{}")
            link.symlink_to(real)
            with self.assertRaises(OSError):
                read_health_snapshot(link)


if __name__ == "__main__":
    unittest.main()
