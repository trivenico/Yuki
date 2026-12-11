import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from automation.recurrence import RecurrenceRule
from automation.recurring_dispatcher import RecurringTaskDispatcher
from automation.recurring_job_store import RecurringJobStore
from automation.recurring_scheduler import RecurringSchedulerWorker
from automation.workflow_store import WorkflowRunStore


class _StopAfter:
    def __init__(self, waits):
        self.waits = waits
        self.count = 0
        self.stopped = False

    def is_set(self):
        return self.stopped

    def wait(self, timeout):
        self.count += 1
        if self.count >= self.waits:
            self.stopped = True
            return True
        return False


class RecurringSchedulerWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.recurring = RecurringJobStore(root / "recurring.sqlite3")
        self.workflows = WorkflowRunStore(str(root / "workflows.sqlite3"))
        now = datetime.now(timezone.utc)
        future = now + timedelta(days=30)
        self.recurring.create(
            name="Future review",
            rule=RecurrenceRule(
                frequency="daily", start_date=future.date(),
                local_time=time(future.hour, future.minute), timezone_name="UTC",
            ),
            workflow_definition=[{
                "name": "review", "action": "emit",
                "argument": "Review status", "requires_approval": True,
            }],
            now=now,
        )
        dispatcher = RecurringTaskDispatcher(self.recurring, self.workflows)
        self.worker = RecurringSchedulerWorker(
            dispatcher, worker_id="scheduler-test",
            poll_interval_seconds=0.1, lease_seconds=30, batch_limit=5,
        )

    def test_run_once_updates_health_and_is_bounded(self):
        cycle = self.worker.run_once()
        self.assertEqual(cycle.claimed, 0)
        self.assertEqual(cycle.dispatched, 0)
        health = self.worker.health
        self.assertEqual(health.status, "healthy")
        self.assertEqual(health.cycles, 1)
        self.assertIsNotNone(health.last_started_at)
        self.assertIsNotNone(health.last_finished_at)
        self.assertIsNotNone(health.last_success_at)

    def test_run_forever_stops_cleanly_between_cycles(self):
        stop = _StopAfter(2)
        self.worker.run_forever(stop)
        health = self.worker.health
        self.assertEqual(stop.count, 2)
        self.assertEqual(health.status, "stopped")
        self.assertEqual(health.cycles, 2)

    def test_run_forever_publishes_start_cycle_and_stopped_health(self):
        stop = _StopAfter(1)
        snapshots = []
        self.worker.run_forever(stop, on_health=snapshots.append)
        self.assertEqual([item.status for item in snapshots], ["starting", "healthy", "stopped"])

    def test_transient_store_error_degrades_then_recovers(self):
        original = self.worker.dispatcher.run_once
        calls = {"count": 0}

        def fail_once(**kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("temporary database issue")
            return original(**kwargs)

        self.worker.dispatcher.run_once = fail_once
        with self.assertRaises(OSError):
            self.worker.run_once()
        self.assertEqual(self.worker.health.status, "degraded")
        self.assertEqual(self.worker.health.last_error_code, "OSError")

        self.worker.dispatcher.run_once = original
        self.worker.run_once()
        self.assertEqual(self.worker.health.status, "healthy")
        self.assertEqual(self.worker.health.cycles, 2)
        self.assertEqual(self.worker.health.retryable_failures, 1)

    def test_rejects_unbounded_or_invalid_configuration(self):
        with self.assertRaises(ValueError):
            RecurringSchedulerWorker(
                self.worker.dispatcher, worker_id="worker",
                poll_interval_seconds=0,
            )
        with self.assertRaises(ValueError):
            RecurringSchedulerWorker(
                self.worker.dispatcher, worker_id="worker", batch_limit=101,
            )

    def test_requires_stop_event_contract(self):
        with self.assertRaises(TypeError):
            self.worker.run_forever(object())


if __name__ == "__main__":
    unittest.main()
