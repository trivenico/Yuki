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

    def test_expired_lease_increments_generation_and_fences_stale_release(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            old = store.try_acquire("learning", "process-a", ttl_seconds=10, now=100)
            new = store.try_acquire("learning", "process-b", ttl_seconds=10, now=111)
            self.assertEqual(old.generation, 1)
            self.assertEqual(new.generation, 2)
            self.assertFalse(store.is_current(old, now=112))
            self.assertTrue(store.is_current(new, now=112))
            self.assertFalse(store.release(old))
            self.assertTrue(store.is_current(new, now=112))

    def test_same_holder_reacquisition_after_expiry_advances_fencing_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            old = store.try_acquire("learning", "same-process", ttl_seconds=10, now=100)
            new = store.try_acquire("learning", "same-process", ttl_seconds=10, now=111)
            self.assertEqual(new.generation, old.generation + 1)
            self.assertFalse(store.is_current(old, now=112))
            self.assertTrue(store.is_current(new, now=112))

    def test_renewal_requires_current_unexpired_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            lease = store.try_acquire("learning", "process-a", ttl_seconds=10, now=100)
            renewed = store.renew(lease, ttl_seconds=20, now=105)
            self.assertIsNotNone(renewed)
            self.assertEqual(renewed.generation, lease.generation)
            self.assertTrue(store.is_current(renewed, now=124))
            self.assertFalse(store.is_current(renewed, now=125))
            self.assertIsNone(store.renew(renewed, ttl_seconds=20, now=125))

    def test_release_is_holder_and_generation_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            lease = store.try_acquire("learning", "process-a", ttl_seconds=10, now=100)
            self.assertFalse(store.release(type(lease)(
                lease.name, "process-b", lease.generation, lease.expires_at,
            )))
            self.assertTrue(store.is_current(lease, now=101))
            self.assertTrue(store.release(lease))
            self.assertFalse(store.is_current(lease, now=101))

    def test_rejects_non_finite_clock_values_without_writing_lease_state(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            for invalid in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(now=invalid):
                    with self.assertRaisesRegex(ValueError, "lease_clock_invalid"):
                        store.try_acquire("learning", "process-a", now=invalid)
            lease = store.try_acquire("learning", "process-a", ttl_seconds=30, now=100)
            for invalid in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(renew_now=invalid):
                    with self.assertRaisesRegex(ValueError, "lease_clock_invalid"):
                        store.renew(lease, now=invalid)
                with self.subTest(check_now=invalid):
                    with self.assertRaisesRegex(ValueError, "lease_clock_invalid"):
                        store.is_current(lease, now=invalid)
            self.assertTrue(store.is_current(lease, now=101))

    def test_rejects_non_finite_ttl_and_forged_lease_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            for invalid in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(ttl=invalid):
                    with self.assertRaisesRegex(ValueError, "lease_ttl_out_of_range"):
                        store.try_acquire("learning", "process-a", ttl_seconds=invalid)
            lease = store.try_acquire("learning", "process-a", ttl_seconds=30, now=100)
            forged = type(lease)(lease.name, lease.holder_id, True, lease.expires_at)
            with self.assertRaisesRegex(ValueError, "lease_generation_invalid"):
                store.renew(forged, now=101)
            with self.assertRaisesRegex(ValueError, "lease_generation_invalid"):
                store.is_current(forged, now=101)
            with self.assertRaisesRegex(ValueError, "lease_generation_invalid"):
                store.release(forged)

    def test_rejects_unrepresentably_large_integer_clock_and_ttl_values(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            enormous = 10 ** 1000
            with self.assertRaisesRegex(ValueError, "lease_clock_invalid"):
                store.try_acquire("learning", "process-a", now=enormous)
            with self.assertRaisesRegex(ValueError, "lease_ttl_out_of_range"):
                store.try_acquire("learning", "process-a", ttl_seconds=enormous)
            lease = store.try_acquire("learning", "process-a", ttl_seconds=30, now=100)
            forged = type(lease)(lease.name, lease.holder_id, lease.generation, enormous)
            with self.assertRaisesRegex(ValueError, "lease_expiry_invalid"):
                store.renew(forged, now=101)
            with self.assertRaisesRegex(ValueError, "lease_expiry_invalid"):
                store.is_current(forged, now=101)
            with self.assertRaisesRegex(ValueError, "lease_expiry_invalid"):
                store.release(forged)

    def test_validates_ttl_and_lease_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteMaintenanceLeaseStore(str(Path(directory) / "leases.sqlite3"))
            with self.assertRaises(ValueError):
                store.try_acquire("learning", "process-a", ttl_seconds=4)
            with self.assertRaises(ValueError):
                store.try_acquire("bad\x00name", "process-a")


if __name__ == "__main__":
    unittest.main()
