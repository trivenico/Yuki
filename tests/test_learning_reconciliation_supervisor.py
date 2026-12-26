"""Lifecycle and retry tests for the opt-in learning supervisor."""
from __future__ import annotations

from threading import Event
import tempfile
from pathlib import Path
from time import monotonic, sleep, time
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

    def test_rejects_unsafe_supervisor_configuration(self):
        worker = self._worker()
        invalid_options = (
            {"interval_seconds": True},
            {"interval_seconds": float("nan")},
            {"max_backoff_seconds": 0},
            {"batch_size": 101},
            {"lease_name": "learning\\x00reconciliation"},
            {"lease_ttl_seconds": True},
        )
        for options in invalid_options:
            with self.subTest(options=options):
                with self.assertRaises((TypeError, ValueError)):
                    LearningReconciliationSupervisor(
                        worker, owner_source=lambda: [], **options,
                    )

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

    def test_failures_are_counted_without_exposing_exception_text(self):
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

    def test_shutdown_timeout_does_not_close_worker_under_live_thread(self):
        entered, release = Event(), Event()
        class Runtime:
            def reconcile_learning_events(self, *, actor_id, limit):
                return {"scanned": 0, "recorded": 0, "skipped": 0, "last_event_id": 0}
        class BlockingWorker(LearningReconciliationWorker):
            def run_once(self, owner_ids, *, batch_size=100):
                entered.set()
                release.wait(2)
                return {"owners": 0, "scanned": 0, "recorded": 0, "skipped": 0}
        worker = BlockingWorker(Runtime(), owner_authorizer=lambda _owner: True)
        supervisor = LearningReconciliationSupervisor(
            worker, owner_source=lambda: ["owner"], interval_seconds=60,
        )
        supervisor.start()
        self.assertTrue(entered.wait(2))
        with self.assertRaisesRegex(
            LearningReconciliationSupervisorError, "shutdown_timeout_worker_still_running",
        ):
            supervisor.stop(timeout_seconds=0)
        self.assertFalse(worker.closed)
        release.set()
        supervisor.stop(timeout_seconds=2)
        self.assertTrue(worker.closed)
\n
    def test_lease_heartbeat_keeps_long_batch_exclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "leases.sqlite3")
            store = SQLiteMaintenanceLeaseStore(path)
            contender = SQLiteMaintenanceLeaseStore(path)
            entered, release = Event(), Event()
            calls = []

            class Runtime:
                def reconcile_learning_events(self, *, actor_id, limit):
                    calls.append(actor_id)
                    if actor_id == "first":
                        entered.set()
                        release.wait(8)
                    return {"scanned": 1, "recorded": 1, "skipped": 0, "last_event_id": 1}

            worker = LearningReconciliationWorker(
                Runtime(), owner_authorizer=lambda _owner: True,
            )
            supervisor = LearningReconciliationSupervisor(
                worker, owner_source=lambda: ["first", "second"],
                interval_seconds=60, lease_store=store,
                holder_id="heartbeat-owner", lease_ttl_seconds=5,
            )
            supervisor.start()
            self.assertTrue(entered.wait(2))
            sleep(6)
            self.assertIsNone(contender.try_acquire(
                "learning-reconciliation", "competing-owner", ttl_seconds=30,
            ))
            release.set()
            self._wait_for(lambda: supervisor.health()["last_success_at"] is not None)
            self.assertEqual(calls, ["first", "second"])
            supervisor.stop(timeout_seconds=2)

    def test_lease_takeover_cancels_remaining_owners_and_never_reports_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "leases.sqlite3")
            store = SQLiteMaintenanceLeaseStore(path)
            takeover_store = SQLiteMaintenanceLeaseStore(path)
            entered, release = Event(), Event()
            calls = []

            class Runtime:
                def reconcile_learning_events(self, *, actor_id, limit):
                    calls.append(actor_id)
                    if actor_id == "first":
                        entered.set()
                        release.wait(8)
                    return {"scanned": 1, "recorded": 1, "skipped": 0, "last_event_id": 1}

            worker = LearningReconciliationWorker(
                Runtime(), owner_authorizer=lambda _owner: True,
            )
            supervisor = LearningReconciliationSupervisor(
                worker, owner_source=lambda: ["first", "second"],
                interval_seconds=60, lease_store=store,
                holder_id="original-owner", lease_ttl_seconds=5,
            )
            supervisor.start()
            self.assertTrue(entered.wait(2))
            takeover = takeover_store.try_acquire(
                "learning-reconciliation", "takeover-owner",
                ttl_seconds=30, now=time() + 10,
            )
            self.assertIsNotNone(takeover)
            release.set()
            self._wait_for(lambda: supervisor.health()["last_failure_at"] is not None)
            health = supervisor.health()
            self.assertEqual(calls, ["first"])
            self.assertIsNone(health["last_success_at"])
            self.assertEqual(health["totals"]["owners"], 0)
            self.assertEqual(health["last_error_code"], "reconciliation_cancelled")
            self.assertIsNone(health["lease_generation"])
            supervisor.stop(timeout_seconds=2)
            self.assertTrue(takeover_store.is_current(takeover))



if __name__ == "__main__":
    unittest.main()
