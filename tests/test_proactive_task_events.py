from dataclasses import dataclass

import pytest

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


def test_task_event_monitor_creates_owner_scoped_alert_without_copying_payload(tmp_path):
    runtime = FakeTaskRuntime(
        [Summary("task-1")],
        {"task-1": [
            Event("task.created", 1, {"name": "private task content"}),
            Event("task.failed", 2, {"error_code": "worker_error", "secret": "never expose"}),
        ]},
    )
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite3")
    monitor = ProactiveTaskEventMonitor(
        runtime, store, notifications_enabled_for=lambda actor: actor == "owner-a",
    )

    report = monitor.run_once(actor_id="owner-a")

    assert report.scanned_tasks == 1
    assert report.scanned_events == 2
    assert report.alerts_created == 1
    assert report.notification_events_queued == 1
    alerts = store.recent(owner_id="owner-a")
    assert len(alerts) == 1
    assert alerts[0]["category"] == "task.failed"
    assert alerts[0]["subject"] == "task-1:2"
    assert "secret" not in alerts[0]["message"]
    assert runtime.calls[0] == ("list", "owner-a", 100)


def test_task_event_monitor_is_idempotent_across_repeated_scans(tmp_path):
    runtime = FakeTaskRuntime(
        [Summary("task-2")],
        {"task-2": [Event("task.failed", 4, {"error_code": "failed"})]},
    )
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite3")
    monitor = ProactiveTaskEventMonitor(
        runtime, store, notifications_enabled_for=lambda _: True,
    )

    first = monitor.run_once(actor_id="owner-a")
    second = monitor.run_once(actor_id="owner-a")

    assert first.notification_events_queued == 1
    assert first.alerts_created == 1
    assert second.notification_events_queued == 0
    assert second.alerts_created == 0
    history = store.notification_history(owner_id="owner-a")
    assert len(history) == 1
    assert store.recent(owner_id="owner-a")[0]["occurrence_count"] == 1


def test_monitor_records_alert_history_but_respects_disabled_notifications(tmp_path):
    runtime = FakeTaskRuntime(
        [Summary("task-3")],
        {"task-3": [Event("task.interrupted", 8, {"private": "data"})]},
    )
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite3")
    monitor = ProactiveTaskEventMonitor(
        runtime, store, notifications_enabled_for=lambda _: False,
    )

    report = monitor.run_once(actor_id="owner-a")

    assert report.alerts_created == 1
    assert report.notification_events_queued == 0
    assert len(store.recent(owner_id="owner-a")) == 1
    assert store.notification_history(owner_id="owner-a") == []


def test_monitor_ignores_progress_and_completion_events(tmp_path):
    runtime = FakeTaskRuntime(
        [Summary("task-4")],
        {"task-4": [
            Event("task.progress", 2, {"message": "working"}),
            Event("task.completed", 3, {"result": "sensitive result"}),
        ]},
    )
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite3")
    monitor = ProactiveTaskEventMonitor(
        runtime, store, notifications_enabled_for=lambda _: True,
    )

    report = monitor.run_once(actor_id="owner-a")

    assert report.scanned_events == 2
    assert report.alerts_created == 0
    assert store.recent(owner_id="owner-a") == []


def test_monitor_fails_closed_on_invalid_identity_preference_and_bounds(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite3")
    runtime = FakeTaskRuntime([Summary("task-5")], {})
    monitor = ProactiveTaskEventMonitor(
        runtime, store, notifications_enabled_for=lambda _: 1,
    )
    with pytest.raises(ValueError):
        monitor.run_once(actor_id="")
    with pytest.raises(ValueError, match="boolean"):
        monitor.run_once(actor_id="owner-a")

    monitor = ProactiveTaskEventMonitor(
        runtime, store, notifications_enabled_for=lambda _: False, task_limit=1,
    )
    runtime.summaries = [Summary("task-5"), Summary("task-6")]
    with pytest.raises(ValueError, match="bound"):
        monitor.run_once(actor_id="owner-a")


def test_monitor_requires_recent_owner_authorized_task_event_reader(tmp_path):
    class IncompleteRuntime:
        def list_task_summaries(self, *, actor_id, limit):
            return []

        def events(self, *, actor_id, task_id, limit):
            return []

    store = ProactiveAlertStore(tmp_path / "alerts.sqlite3")
    with pytest.raises(TypeError, match="recent_events"):
        ProactiveTaskEventMonitor(
            IncompleteRuntime(), store, notifications_enabled_for=lambda _: False,
        )
