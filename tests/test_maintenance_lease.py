"""Regression tests for SQLite-backed maintenance leadership leases."""
from __future__ import annotations

import tempfile
from pathlib import Path
import unittest

from automation.maintenance_lease import SQLiteMaintenanceLeaseStore


class MaintenanceLeaseTests(unittest.TestCase):
    def test_only_one_holder_acquires_an_unexpired_lease_across_store_instances(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "leases.sqlite3")
            first = SQLiteMaintenanceLeaseStore(path)
            second = SQLiteMaintenanceLeaseStore(path)
            lease = first.try_acquire("learning", "process-a", ttl_seconds=30, now=100)
            self.assertIsNotNone(lease)
            self.assertIsNone(second.try_acquire("learning", "process-b", ttl_seconds=30, now=101))
            self.assertTrue(second.is_current(lease, now=101))

    def test_expired_takeover_increments_generation_and_fences_stale_release(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            first = store.try_acquire("learning", "process-a", ttl_seconds=30, now=100)
            second = store.try_acquire("learning", "process-b", ttl_seconds=30, now=131)
            self.assertEqual(second.generation, first.generation + 1)
            self.assertFalse(store.release(first))
            self.assertTrue(store.is_current(second, now=132))

    def test_renewal_requires_the_current_unexpired_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            lease = store.try_acquire("learning", "process-a", ttl_seconds=30, now=100)
            renewed = store.renew(lease, ttl_seconds=30, now=110)
            self.assertEqual(renewed.generation, lease.generation)
            self.assertIsNone(store.renew(lease, ttl_seconds=30, now=141))

    def test_clock_values_must_be_finite_and_numeric(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            for invalid in (True, "100", float("nan"), float("inf"), float("-inf")):
                with self.subTest(invalid=invalid):
                    with self.assertRaises(ValueError):
                        store.try_acquire("learning", "process-a", now=invalid)
            lease = store.try_acquire("learning", "process-a", now=100)
            for invalid in (True, "110", float("nan"), float("inf")):
                with self.subTest(renew_invalid=invalid):
                    with self.assertRaises(ValueError):
                        store.renew(lease, now=invalid)
                with self.subTest(is_current_invalid=invalid):
                    with self.assertRaises(ValueError):
                        store.is_current(lease, now=invalid)

    def test_invalid_lease_objects_are_rejected(self):
        from automation.maintenance_lease import MaintenanceLease
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            invalid = MaintenanceLease("learning", "holder", True, 200.0)
            with self.assertRaises(ValueError):
                store.renew(invalid, now=100)


if __name__ == "__main__":
    unittest.main()
