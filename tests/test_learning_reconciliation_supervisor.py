"""Lifecycle and retry tests for the opt-in learning supervisor."""
from __future__ import annotations

from threading import Event
import tempfile
from pathlib import Path
from time import monotonic, sleep
import unittest

from automation.learning_reconciliation import LearningReconciliationWorker
from automation.maintenance_lease import SQLiteMaintenanceLeaseStore
from automation.learning_reconciliation_supervisor import (
    LearningReconciliationSupervisor,
    LearningReconciliationSupervisorError,
)


class LearningReconciliationSupervisorTests(unittest.TestCase):
    def _worker(self):
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                return {"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": 0}
        return LearningReconciliationWorker(
            Runtime(), owner_authorizer=lambda _owner: True,
        )

    def _wait_for(self, predicate, timeout=3.0):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if predicate():
                return
            sleep(0.01)
        self.fail("condition_not_reached_before_timeout")

    def test_constructor_does_not_start_and_explicit_start_stops(self):
        invoked = Event()
        supervisor = LearningReconciliationSupervisor(
            self._worker(), owner_source=lambda: (invoked.set() or []),
            interval_seconds=60,
        )
        self.assertEqual(supervisor.health()["state"], "stopped")
        self.assertFalse(invoked.is_set())
        supervisor.start()
        self.assertTrue(invoked.wait(2))
        self._wait_for(lambda: supervisor.health()["runs"] >= 1)
        self.assertEqual(supervisor.health()["state"], "running")
        supervisor.stop(timeout_seconds=2)
        self.assertEqual(supervisor.health()["state"], "closed")
        with self.assertRaisesRegex(LearningReconciliationSupervisorError, "supervisor_closed"):
            supervisor.start()

    def test_failures_are_counted_and_health_does_not_expose_exception_text(self):
        invoked = Event()
        def broken_owner_source():
            invoked.set()
            raise RuntimeError("sensitive owner identifier and SQL details")
        supervisor = LearningReconciliationSupervisor(
            self._worker(), owner_source=broken_owner_source,
            interval_seconds=1, max_backoff_seconds=1,
        )
        supervisor.start()
        self.assertTrue(invoked.wait(2))
        self._wait_for(lambda: supervisor.health()["consecutive_failures"] == 1)
        health = supervisor.health()
        self.assertEqual(health["last_error_code"], "reconciliation_run_failed")
        self.assertNotIn("sensitive", repr(health))
        supervisor.stop(timeout_seconds=2)

    def test_sqlite_lease_blocks_second_supervisor_until_released(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "leases.sqlite3")
            first_store = SQLiteMaintenanceLeaseStore(path)
            second_store = SQLiteMaintenanceLeaseStore(path)
            held = first_store.try_acquire("learning", "other-process", ttl_seconds=30)
            invoked = Event()
            supervisor = LearningReconciliationSupervisor(
                self._worker(), owner_source=lambda: (invoked.set() or []),
                interval_seconds=1, max_backoff_seconds=1,
                lease_store=second_store, holder_id="this-process",
                lease_ttl_seconds=30,
            )
            supervisor.start()
            self._wait_for(lambda: supervisor.health()["lease_contentions"] >= 1)
            self.assertFalse(invoked.is_set())
            self.assertTrue(first_store.release(held))
            self.assertTrue(invoked.wait(3))
            self.assertTrue(supervisor.health()["lease_enabled"])
            supervisor.stop(timeout_seconds=2)

    def test_lost_lease_is_discarded_and_reacquired(self):
        with tempfile.TemporaryDirectory() as directory:
            class ExpiringOnceStore(SQLiteMaintenanceLeaseStore):
                def __init__(self, path):
                    super().__init__(path)
                    self.acquire_calls = 0
                    self.renew_calls = 0
                def try_acquire(self, *args, **kwargs):
                    self.acquire_calls += 1
                    return super().try_acquire(*args, **kwargs)
                def renew(self, lease, **kwargs):
                    self.renew_calls += 1
                    if self.renew_calls == 1:
                        return None
                    return super().renew(lease, **kwargs)

            store = ExpiringOnceStore(str(Path(directory) / "leases.sqlite3"))
            invoked = Event()
            calls = []
            def owner_source():
                calls.append(1)
                if len(calls) >= 2:
                    invoked.set()
                return []
            supervisor = LearningReconciliationSupervisor(
                self._worker(), owner_source=owner_source,
                interval_seconds=1, max_backoff_seconds=1,
                lease_store=store, holder_id="lease-recovery-test",
                lease_ttl_seconds=30,
            )
            supervisor.start()
            self.assertTrue(invoked.wait(4))
            self.assertGreaterEqual(store.acquire_calls, 2)
            self.assertEqual(store.renew_calls, 1)
            supervisor.stop(timeout_seconds=2)

    def test_rejects_unsafe_configuration(self):
        with self.assertRaises(ValueError):
            LearningReconciliationSupervisor(
                self._worker(), owner_source=lambda: [], interval_seconds=0,
            )
        with self.assertRaises(ValueError):
            LearningReconciliationSupervisor(
                self._worker(), owner_source=lambda: [], batch_size=101,
            )


if __name__ == "__main__":
    unittest.main()
