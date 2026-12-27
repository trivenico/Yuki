from datetime import datetime, timedelta, timezone

import pytest

from core.proactive_alerts import ProactiveAlertStore
from core.proactive_notification_dispatcher import ProactiveNotificationDispatcher


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += timedelta(seconds=seconds)


def record(store, *, owner="owner-a"):
    return store.observe(
        owner_id=owner,
        category="task.failed",
        subject="task-42",
        message="Task failed and needs review.",
        notifications_enabled=True,
        now=datetime(2026, 12, 27, 12, tzinfo=timezone.utc),
    )


def test_disabled_preference_does_not_claim_or_deliver(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    record(store)
    calls = []
    dispatcher = ProactiveNotificationDispatcher(
        store, lambda event: calls.append(event) or True,
        notifications_enabled_for=lambda _owner: False,
    )
    assert dispatcher.dispatch_one(owner_id="owner-a").status == "disabled"
    assert calls == []
    assert store.notification_history(owner_id="owner-a")[0]["status"] == "pending"


def test_preference_revoked_after_claim_releases_without_attempt(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    item = record(store)
    clock = Clock()
    states = iter([True, False])
    delivered = []
    dispatcher = ProactiveNotificationDispatcher(
        store, lambda event: delivered.append(event) or True,
        notifications_enabled_for=lambda _owner: next(states),
        clock=clock,
    )
    result = dispatcher.dispatch_one(owner_id="owner-a")
    assert result.status == "disabled"
    assert result.notification_id == item["notification_id"]
    assert delivered == []
    history = store.notification_history(owner_id="owner-a")[0]
    assert history["status"] == "pending"
    assert history["attempts"] == 0


def test_delivery_success_hides_lease_and_records_outcome(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    item = record(store)
    delivered = []
    dispatcher = ProactiveNotificationDispatcher(
        store, lambda event: delivered.append(event) or True,
        notifications_enabled_for=lambda owner: owner == "owner-a",
        clock=Clock(),
    )
    result = dispatcher.dispatch_one(owner_id="owner-a")
    assert result.status == "delivered"
    assert result.notification_id == item["notification_id"]
    assert len(delivered) == 1
    assert "lease_token" not in delivered[0]
    history = store.notification_history(owner_id="owner-a")[0]
    assert history["status"] == "delivered"
    assert history["attempts"] == 1
    assert history["delivered_at"] is not None


def test_transport_failure_uses_backoff_and_redacts_exception_text(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    record(store)
    clock = Clock()

    def fail(_event):
        raise RuntimeError("private payload and secret token")

    dispatcher = ProactiveNotificationDispatcher(
        store, fail, notifications_enabled_for=lambda _owner: True,
        max_attempts=2, clock=clock,
    )
    first = dispatcher.dispatch_one(owner_id="owner-a")
    assert first.status == "retry_scheduled"
    history = store.notification_history(owner_id="owner-a")[0]
    assert history["status"] == "pending"
    assert history["last_error_type"] == "RuntimeError"
    assert "secret" not in str(history)

    assert dispatcher.dispatch_one(owner_id="owner-a").status == "empty"
    clock.advance(5)
    second = dispatcher.dispatch_one(owner_id="owner-a")
    assert second.status == "retry_scheduled"
    history = store.notification_history(owner_id="owner-a")[0]
    assert history["status"] == "failed"
    assert history["attempts"] == 2


def test_only_true_transport_result_counts_as_delivery(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    record(store)
    dispatcher = ProactiveNotificationDispatcher(
        store, lambda _event: 1,
        notifications_enabled_for=lambda _owner: True,
        clock=Clock(),
    )
    result = dispatcher.dispatch_one(owner_id="owner-a")
    assert result.status == "retry_scheduled"
    assert store.notification_history(owner_id="owner-a")[0]["status"] == "pending"


def test_invalid_second_preference_releases_claim_and_fails_closed(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    record(store)
    states = iter([True, 1])
    dispatcher = ProactiveNotificationDispatcher(
        store, lambda _event: True,
        notifications_enabled_for=lambda _owner: next(states),
        clock=Clock(),
    )
    with pytest.raises(ValueError):
        dispatcher.dispatch_one(owner_id="owner-a")
    history = store.notification_history(owner_id="owner-a")[0]
    assert history["status"] == "pending"
    assert history["attempts"] == 0
