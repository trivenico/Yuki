import os
import tempfile
import unittest
from pathlib import Path

from automation.recurring_scheduler_service import (
    acquire_process_lock, build_scheduler, load_settings, release_process_lock,
)


class RecurringSchedulerServiceTests(unittest.TestCase):
    def test_requires_persistent_database_path(self):
        with self.assertRaises(ValueError):
            load_settings({})
        with self.assertRaises(ValueError):
            load_settings({"YUKI_RECURRING_DATABASE_PATH": ":memory:"})

    def test_loads_and_bounds_environment_settings(self):
        settings = load_settings({
            "YUKI_RECURRING_DATABASE_PATH": "/tmp/yuki-recurring.sqlite3",
            "YUKI_RECURRING_WORKER_ID": "worker-a",
            "YUKI_RECURRING_POLL_SECONDS": "2.5",
            "YUKI_RECURRING_LEASE_SECONDS": "90",
            "YUKI_RECURRING_BATCH_LIMIT": "10",
        })
        self.assertEqual(settings.worker_id, "worker-a")
        self.assertEqual(settings.poll_interval_seconds, 2.5)
        self.assertEqual(settings.lease_seconds, 90)
        self.assertEqual(settings.batch_limit, 10)
        self.assertTrue(Path(settings.database_path).is_absolute())

    def test_rejects_invalid_numeric_settings_and_worker_id(self):
        base = {"YUKI_RECURRING_DATABASE_PATH": "/tmp/yuki.sqlite3"}
        for key, value in (
            ("YUKI_RECURRING_POLL_SECONDS", "0"),
            ("YUKI_RECURRING_POLL_SECONDS", "nan"),
            ("YUKI_RECURRING_LEASE_SECONDS", "3601"),
            ("YUKI_RECURRING_BATCH_LIMIT", "101"),
            ("YUKI_RECURRING_BATCH_LIMIT", "many"),
            ("YUKI_RECURRING_WORKER_ID", " "),
        ):
            with self.subTest(key=key, value=value):
                with self.assertRaises(ValueError):
                    load_settings({**base, key: value})

    @unittest.skipUnless(os.name == "posix", "scheduler singleton lock uses POSIX flock")
    def test_process_lock_rejects_a_second_scheduler_for_same_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "recurring.sqlite3")
            first = acquire_process_lock(database)
            try:
                with self.assertRaises(RuntimeError):
                    acquire_process_lock(database)
            finally:
                release_process_lock(first)
            second = acquire_process_lock(database)
            release_process_lock(second)

    def test_builds_scheduler_against_one_persistent_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = str(Path(directory) / "recurring.sqlite3")
            settings = load_settings({"YUKI_RECURRING_DATABASE_PATH": database,
                                      "YUKI_RECURRING_WORKER_ID": "test-worker"})
            scheduler = build_scheduler(settings)
            cycle = scheduler.run_once()
            self.assertEqual(cycle.claimed, 0)
            self.assertEqual(cycle.dispatched, 0)
            self.assertEqual(scheduler.health.status, "healthy")
            self.assertTrue(Path(database).exists())


if __name__ == "__main__":
    unittest.main()
