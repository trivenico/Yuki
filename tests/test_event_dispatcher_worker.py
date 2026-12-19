import tempfile
import unittest
from pathlib import Path

from automation.event_dispatcher_worker import EventDispatcherWorker
from automation.event_inbox import EventInboxStore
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


class EventDispatcherWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = str(Path(self.tmp.name) / "events.sqlite3")
        self.inbox = EventInboxStore(path)
        self.workflows = WorkflowRunStore(path)
        self.definition = [{
            "name": "review", "action": "emit",
            "argument": "Review event", "requires_approval": True,
        }]
        self.worker = EventDispatcherWorker(
            self.inbox, self.workflows, worker_id="event-worker",
            poll_interval_seconds=0.1, lease_seconds=30, batch_limit=5,
        )

    def accept(self):
        return self.inbox.accept(
            owner_id="owner-1", event_type="task.created",
            idempotency_key="event-1", payload={"id": "task-1"},
            workflow_name="review-task", definition=self.definition,
        )

    def test_run_once_dispatches_and_updates_health(self):
        self.accept()
        cycle = self.worker.run_once()
        self.assertEqual(cycle.claimed, 1)
        self.assertEqual(cycle.dispatched, 1)
        self.assertEqual(cycle.retryable_failures, 0)
        self.assertEqual(self.worker.health.status, "healthy")
        self.assertEqual(self.worker.health.dispatched, 1)

    def test_run_forever_publishes_health_and_stops(self):
        stop = _StopAfter(1)
        snapshots = []
        self.worker.run_forever(stop, on_health=snapshots.append)
        self.assertEqual(stop.count, 1)
        self.assertEqual([item.status for item in snapshots], ["starting", "healthy", "stopped"])

    def test_transient_error_is_recorded_and_polling_recovers(self):
        original = self.inbox.dispatch_pending
        calls = {"count": 0}

        def fail_once(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("temporary")
            return original(*args, **kwargs)

        self.inbox.dispatch_pending = fail_once
        with self.assertRaises(OSError):
            self.worker.run_once()
        self.assertEqual(self.worker.health.status, "degraded")
        self.assertEqual(self.worker.health.last_error_code, "OSError")
        self.inbox.dispatch_pending = original
        self.worker.run_once()
        self.assertEqual(self.worker.health.status, "healthy")
        self.assertEqual(self.worker.health.cycles, 2)

    def test_lost_lease_is_reported_as_degraded(self):
        self.inbox.dispatch_pending = lambda *args, **kwargs: [
            {"event_id": "evt", "state": "lease_lost", "workflow_run_id": "run"}
        ]
        cycle = self.worker.run_once()
        self.assertEqual(cycle.retryable_failures, 1)
        self.assertEqual(self.worker.health.status, "degraded")
        self.assertEqual(self.worker.health.last_error_code, "dispatch_not_acknowledged")

    def test_rejects_invalid_bounds(self):
        with self.assertRaises(ValueError):
            EventDispatcherWorker(
                self.inbox, self.workflows, worker_id="worker",
                batch_limit=101,
            )
        with self.assertRaises(TypeError):
            self.worker.run_forever(object())


    def test_owner_scoped_worker_dispatches_only_matching_owner(self):
        first = self.accept()
        second = self.inbox.accept(
            owner_id="owner-2", event_type="task.created",
            idempotency_key="event-2", payload={"id": "task-2"},
            workflow_name="review-task", definition=self.definition,
        )
        scoped = EventDispatcherWorker(
            self.inbox, self.workflows, worker_id="owner-one-dispatcher",
            owner_id="owner-1", batch_limit=5,
        )
        cycle = scoped.run_once()
        self.assertEqual(cycle.claimed, 1)
        self.assertEqual(cycle.dispatched, 1)
        self.assertEqual(self.inbox.get(first["event_id"], owner_id="owner-1")["state"], "dispatched")
        self.assertEqual(self.inbox.get(second["event_id"], owner_id="owner-2")["state"], "pending")

if __name__ == "__main__":
    unittest.main()
