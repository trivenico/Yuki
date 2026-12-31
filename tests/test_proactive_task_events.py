"""Standard-library regression coverage for proactive task-event monitoring."""
from dataclasses import dataclass
import tempfile
import unittest
from pathlib import Path

from core.proactive_alerts import ProactiveAlertStore
from core.proactive_task_events import ProactiveTaskEventMonitor


@dataclass
class Summary:
    task_id: str


@dataclass
class Event:
    kind: str
    sequence: int
    payload: dict


class FakeTaskRuntime:
    def __init__(self, summaries, event_map):
        self.summaries = summaries
        self.event_map = event_map
        self.calls = []

    def list_task_summaries(self, *, actor_id, limit):
        self.calls.append(("list", actor_id, limit))
        return self.summaries[:limit]

    def recent_events(self, *, actor_id, task_id, limit):
        self.calls.append(("events", actor_id, task_id, limit))
        return self.event_map.get(task_id, [])[-limit:]


class OverReportingTaskRuntime(FakeTaskRuntime):
    """Simulate a faulty source that ignores the caller's requested page bound."""

    def list_task_summaries(self, *, actor_id, limit):
        self.calls.append(("list", actor_id, limit))
        return list(self.summaries)

    def recent_events(self, *, actor_id, task_id, limit):
        self.calls.append(("events", actor_id, task_id, limit))
        return self.event_map.get(task_id, [])[-limit:]


class ProactiveTaskEventMonitorTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ProactiveAlertStore(Path(self.tempdir.name) / "alerts.sqlite3")

    def tearDown(self):
        self.tempdir.cleanup()

    def test_creates_owner_scoped_alert_without_copying_event_payload(self):
        runtime = FakeTaskRuntime(
            [Summary("task-1")],
            {"task-1": [
                Event("task.created", 1, {"name": "private task content"}),
                Event("task.failed", 2, {"error_code": "worker_error", "secret": "never expose"}),
            ]},
        )
        monitor = ProactiveTaskEventMonitor(
            runtime, self.store, notifications_enabled_for=lambda actor: actor == "owner-a",
        )
        report = monitor.run_once(actor_id="owner-a")
        self.assertEqual(report.scanned_tasks, 1)
        self.assertEqual(report.scanned_events, 2)
        self.assertEqual(report.alerts_created, 1)
        self.assertEqual(report.notification_events_queued, 1)
        alerts = self.store.recent(owner_id="owner-a")
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["category"], "task.failed")
        self.assertEqual(alerts[0]["subject"], "task-1:2")
        self.assertNotIn("secret", alerts[0]["message"])
        self.assertEqual(runtime.calls[0], ("list", "owner-a", 100))

    def test_repeated_scans_are_idempotent(self):
        runtime = FakeTaskRuntime(
            [Summary("task-2")],
            {"task-2": [Event("task.failed", 4, {"error_code": "failed"})]},
        )
        monitor = ProactiveTaskEventMonitor(
            runtime, self.store, notifications_enabled_for=lambda _: True,
        )
        first = monitor.run_once(actor_id="owner-a")
        second = monitor.run_once(actor_id="owner-a")
        self.assertEqual((first.notification_events_queued, first.alerts_created), (1, 1))
        self.assertEqual((second.notification_events_queued, second.alerts_created), (0, 0))
        self.assertEqual(len(self.store.notification_history(owner_id="owner-a")), 1)
        self.assertEqual(self.store.recent(owner_id="owner-a")[0]["occurrence_count"], 1)

    def test_records_alerts_but_respects_disabled_notifications(self):
        runtime = FakeTaskRuntime(
            [Summary("task-3")],
            {"task-3": [Event("task.interrupted", 8, {"private": "data"})]},
        )
        monitor = ProactiveTaskEventMonitor(
            runtime, self.store, notifications_enabled_for=lambda _: False,
        )
        report = monitor.run_once(actor_id="owner-a")
        self.assertEqual(report.alerts_created, 1)
        self.assertEqual(report.notification_events_queued, 0)
        self.assertEqual(len(self.store.recent(owner_id="owner-a")), 1)
        self.assertEqual(self.store.notification_history(owner_id="owner-a"), [])

    def test_ignores_progress_and_completion_events(self):
        runtime = FakeTaskRuntime(
            [Summary("task-4")],
            {"task-4": [
                Event("task.progress", 2, {"message": "working"}),
                Event("task.completed", 3, {"result": "sensitive result"}),
            ]},
        )
        monitor = ProactiveTaskEventMonitor(
            runtime, self.store, notifications_enabled_for=lambda _: True,
        )
        report = monitor.run_once(actor_id="owner-a")
        self.assertEqual(report.scanned_events, 2)
        self.assertEqual(report.alerts_created, 0)
        self.assertEqual(self.store.recent(owner_id="owner-a"), [])

    def test_fails_closed_on_identity_preference_and_bounds(self):
        runtime = FakeTaskRuntime([Summary("task-5")], {})
        monitor = ProactiveTaskEventMonitor(
            runtime, self.store, notifications_enabled_for=lambda _: 1,
        )
        with self.assertRaises(ValueError):
            monitor.run_once(actor_id="")
        with self.assertRaisesRegex(ValueError, "boolean"):
            monitor.run_once(actor_id="owner-a")
        over_reporting_runtime = OverReportingTaskRuntime(
            [Summary("task-5"), Summary("task-6")], {},
        )
        monitor = ProactiveTaskEventMonitor(
            over_reporting_runtime, self.store,
            notifications_enabled_for=lambda _: False, task_limit=1,
        )
        with self.assertRaisesRegex(ValueError, "bound"):
            monitor.run_once(actor_id="owner-a")

    def test_requires_recent_owner_authorized_task_event_reader(self):
        class IncompleteRuntime:
            def list_task_summaries(self, *, actor_id, limit):
                return []
            def events(self, *, actor_id, task_id, limit):
                return []
        with self.assertRaisesRegex(TypeError, "recent_events"):
            ProactiveTaskEventMonitor(
                IncompleteRuntime(), self.store, notifications_enabled_for=lambda _: False,
            )


if __name__ == "__main__":
    unittest.main()
