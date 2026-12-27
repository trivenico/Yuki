from datetime import datetime, timedelta, timezone

from core.proactive_alerts import ProactiveAlertStore


def test_failed_delivery_waits_for_exponential_backoff(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    start = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    observed = store.observe(
        owner_id="owner-a",
        category="specialist.incident",
        subject="research specialist degraded",
        message="The research specialist is repeatedly failing.",
        notifications_enabled=True,
        now=start,
    )
    assert observed["notification_due"] is True

    claim = store.claim_notification(owner_id="owner-a", now=start)
    assert claim is not None
    assert claim["notification_id"] == observed["notification_id"]
    assert store.settle_notification(
        owner_id="owner-a",
        notification_id=claim["notification_id"],
        lease_token=claim["lease_token"],
        delivered=False,
        error=RuntimeError("provider unavailable"),
        now=start,
    )

    assert store.claim_notification(
        owner_id="owner-a", now=start + timedelta(seconds=4)
    ) is None

    retry = store.claim_notification(
        owner_id="owner-a", now=start + timedelta(seconds=5)
    )
    assert retry is not None
    assert retry["attempt"] == 2
    assert retry["notification_id"] == observed["notification_id"]


def test_retry_delay_grows_and_is_capped(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    start = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    item = store.observe(
        owner_id="owner-a",
        category="specialist.incident",
        subject="coding specialist degraded",
        message="The coding specialist is repeatedly failing.",
        notifications_enabled=True,
        now=start,
    )
    claim = store.claim_notification(owner_id="owner-a", now=start)
    assert claim is not None

    assert store.settle_notification(
        owner_id="owner-a",
        notification_id=item["notification_id"],
        lease_token=claim["lease_token"],
        delivered=False,
        error=RuntimeError("provider unavailable"),
        retry_base_seconds=10,
        retry_max_seconds=15,
        now=start,
    )
    history = store.notification_history(owner_id="owner-a")
    assert history[0]["next_attempt_at"] == (start + timedelta(seconds=10)).isoformat(timespec="seconds")

    retry = store.claim_notification(
        owner_id="owner-a", now=start + timedelta(seconds=10)
    )
    assert retry is not None
    assert store.settle_notification(
        owner_id="owner-a",
        notification_id=item["notification_id"],
        lease_token=retry["lease_token"],
        delivered=False,
        error=RuntimeError("provider unavailable"),
        retry_base_seconds=10,
        retry_max_seconds=15,
        now=start + timedelta(seconds=10),
    )
    history = store.notification_history(owner_id="owner-a")
    assert history[0]["next_attempt_at"] == (start + timedelta(seconds=25)).isoformat(timespec="seconds")


def test_retry_success_clears_schedule(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    start = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    item = store.observe(
        owner_id="owner-a",
        category="specialist.incident",
        subject="reporting specialist degraded",
        message="The reporting specialist is repeatedly failing.",
        notifications_enabled=True,
        now=start,
    )
    first = store.claim_notification(owner_id="owner-a", now=start)
    assert first is not None
    assert store.settle_notification(
        owner_id="owner-a",
        notification_id=item["notification_id"],
        lease_token=first["lease_token"],
        delivered=False,
        error=RuntimeError("temporary"),
        max_attempts=2,
        now=start,
    )
    second = store.claim_notification(
        owner_id="owner-a", now=start + timedelta(seconds=5)
    )
    assert second is not None
    assert store.settle_notification(
        owner_id="owner-a",
        notification_id=item["notification_id"],
        lease_token=second["lease_token"],
        delivered=True,
        max_attempts=2,
        now=start + timedelta(seconds=5),
    )
    history = store.notification_history(owner_id="owner-a")
    assert history[0]["status"] == "delivered"
    assert history[0]["next_attempt_at"] is None


def test_expired_final_lease_is_terminalized_after_attempt_limit(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    start = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    item = store.observe(
        owner_id="owner-a",
        category="specialist.incident",
        subject="research specialist unavailable",
        message="The research specialist is unavailable.",
        notifications_enabled=True,
        now=start,
    )
    claim = store.claim_notification(
        owner_id="owner-a", lease_seconds=10, max_attempts=1, now=start
    )
    assert claim is not None
    assert store.claim_notification(
        owner_id="owner-a",
        lease_seconds=10,
        max_attempts=1,
        now=start + timedelta(seconds=10),
    ) is None
    history = store.notification_history(owner_id="owner-a")
    assert history[0]["notification_id"] == item["notification_id"]
    assert history[0]["status"] == "failed"
    assert history[0]["last_error_type"] == "AttemptsExhausted"
    assert history[0]["next_attempt_at"] is None
    assert store.settle_notification(
        owner_id="owner-a",
        notification_id=claim["notification_id"],
        lease_token=claim["lease_token"],
        delivered=True,
        now=start + timedelta(seconds=10),
    ) is False



def test_live_claim_can_be_released_without_consuming_attempt(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    start = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    item = store.observe(
        owner_id="owner-a",
        category="specialist.incident",
        subject="worker needs review",
        message="A worker needs review.",
        notifications_enabled=True,
        now=start,
    )
    claim = store.claim_notification(owner_id="owner-a", now=start)
    assert claim is not None
    assert store.release_notification(
        owner_id="owner-a",
        notification_id=item["notification_id"],
        lease_token=claim["lease_token"],
        now=start + timedelta(seconds=1),
    )
    history = store.notification_history(owner_id="owner-a")
    assert history[0]["status"] == "pending"
    assert history[0]["attempts"] == 0
    assert store.claim_notification(
        owner_id="owner-a", now=start + timedelta(seconds=2)
    ) is not None


def test_expired_or_replaced_claim_cannot_be_released(tmp_path):
    store = ProactiveAlertStore(tmp_path / "alerts.sqlite")
    start = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    item = store.observe(
        owner_id="owner-a",
        category="specialist.incident",
        subject="worker lease expired",
        message="A worker lease expired.",
        notifications_enabled=True,
        now=start,
    )
    claim = store.claim_notification(
        owner_id="owner-a", lease_seconds=1, now=start
    )
    assert claim is not None
    assert not store.release_notification(
        owner_id="owner-a",
        notification_id=item["notification_id"],
        lease_token=claim["lease_token"],
        now=start + timedelta(seconds=1),
    )
    history = store.notification_history(owner_id="owner-a")
    assert history[0]["status"] == "claimed"
    assert history[0]["attempts"] == 1
