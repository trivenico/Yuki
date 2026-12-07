"""Consent-gated bounded worker for proactive notification outbox delivery.

The host supplies trusted owner IDs, a live consent resolver, and a delivery
adapter. The adapter must deduplicate repeated calls by notification_id.
This worker delivers notifications only; it never executes or retries tasks.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Callable, Iterable

from core.proactive_alerts import ProactiveAlertStore
from core.notification_preferences import NotificationPreferenceStore
from automation.agent_catalog import AgentManifestStore
from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore


@dataclass(frozen=True)
class NotificationDeliveryHealth:
    status: str
    cycles: int
    delivered: int
    suppressed: int
    failed: int
    last_finished_at: str | None
    last_error_code: str | None


@dataclass(frozen=True)
class NotificationDeliveryCycle:
    claimed: int
    delivered: int
    suppressed: int
    failed: int


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class PermanentNotificationDeliveryError(Exception):
    """Adapter signal that a notification cannot succeed with another attempt."""


class SpecialistIncidentDeliveryAuthorizer:
    """Recheck opt-in and current approved-manifest ownership at dispatch time."""

    def __init__(self, *, subscription_store: SpecialistIncidentSubscriptionStore,
                 manifest_store: AgentManifestStore) -> None:
        if not isinstance(subscription_store, SpecialistIncidentSubscriptionStore):
            raise TypeError("subscription_store must be a SpecialistIncidentSubscriptionStore")
        if not isinstance(manifest_store, AgentManifestStore):
            raise TypeError("manifest_store must be an AgentManifestStore")
        self.subscription_store = subscription_store
        self.manifest_store = manifest_store

    def __call__(self, *, owner_id: str, category: str, subject: str,
                 notification_id: str) -> bool:
        if category != "specialist_incident":
            return True
        if not isinstance(subject, str) or ":" not in subject:
            return False
        agent_id, transition = subject.rsplit(":", 1)
        if transition not in {"opened", "severity_changed", "recovered"}:
            return False
        return (
            self.subscription_store.is_enabled_for_owner(
                owner_id=owner_id, agent_id=agent_id,
            )
            and self.manifest_store.owner_can_observe_agent(
                owner_id=owner_id, agent_id=agent_id,
            )
        )


class ProactiveNotificationWorker:
    """Deliver only explicitly consented alerts for configured owners."""

    def __init__(
        self,
        store: ProactiveAlertStore,
        *,
        owner_ids: Iterable[str],
        consent_for_owner: Callable[[str], bool] | None = None,
        deliver: Callable[..., object],
        worker_id: str,
        lease_seconds: int = 60,
        max_attempts: int = 5,
        preference_store: NotificationPreferenceStore | None = None,
        channel: str = "in_app",
        authorize_delivery: Callable[..., bool] | None = None,
    ) -> None:
        if not isinstance(store, ProactiveAlertStore):
            raise TypeError("store must be a ProactiveAlertStore.")
        if isinstance(owner_ids, (str, bytes)):
            raise ValueError("owner_ids must be an iterable of owner identifiers, not text.")
        owners = tuple(dict.fromkeys(owner_ids))
        if not owners or len(owners) > 500:
            raise ValueError("owner_ids must contain between 1 and 500 owners.")
        for owner in owners:
            if not isinstance(owner, str) or not owner.strip() or len(owner) > 200 or "\x00" in owner:
                raise ValueError("owner_ids contains an invalid owner.")
        if preference_store is not None and not isinstance(preference_store, NotificationPreferenceStore):
            raise TypeError("preference_store must be a NotificationPreferenceStore.")
        if channel not in {"email", "push", "in_app"}:
            raise ValueError("unsupported notification channel.")
        if authorize_delivery is not None and not callable(authorize_delivery):
            raise TypeError("authorize_delivery must be callable when provided.")
        if (preference_store is None and not callable(consent_for_owner)) or not callable(deliver):
            raise TypeError("a consent resolver or preference store and a delivery adapter are required.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be between 1 and 300.")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20.")
        self.store = store
        self.owner_ids = owners
        self.consent_for_owner = consent_for_owner
        self.preference_store = preference_store
        self.channel = channel
        self.authorize_delivery = authorize_delivery
        self.deliver = deliver
        self.worker_id = worker_id.strip()
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self._lock = threading.Lock()
        self._health = NotificationDeliveryHealth("idle", 0, 0, 0, 0, None, None)

    @property
    def health(self) -> NotificationDeliveryHealth:
        with self._lock:
            return self._health

    def run_forever(
        self,
        stop_event,
        *,
        idle_interval_seconds: float = 2.0,
        error_backoff_initial_seconds: float = 1.0,
        error_backoff_max_seconds: float = 30.0,
        max_consecutive_errors: int = 8,
        on_health: Callable[[NotificationDeliveryHealth], object] | None = None,
    ) -> NotificationDeliveryHealth:
        """Run bounded delivery cycles until stopped or the error limit is reached.

        Shutdown is cooperative between cycles and waits. In-flight adapter
        calls are not forcibly interrupted; their lease may expire if the host
        terminates the process before settlement.
        """
        import math

        for name, value, low, high in (
            ("idle_interval_seconds", idle_interval_seconds, 0.05, 300.0),
            ("error_backoff_initial_seconds", error_backoff_initial_seconds, 0.05, 60.0),
            ("error_backoff_max_seconds", error_backoff_max_seconds, 0.05, 300.0),
        ):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not low <= value <= high):
                raise ValueError(name + " is outside its supported bounds.")
        if error_backoff_max_seconds < error_backoff_initial_seconds:
            raise ValueError("error backoff maximum must be at least its initial value.")
        if type(max_consecutive_errors) is not int or not 1 <= max_consecutive_errors <= 100:
            raise ValueError("max_consecutive_errors must be an integer from 1 to 100.")
        if not callable(getattr(stop_event, "is_set", None)) or not callable(
            getattr(stop_event, "wait", None)
        ):
            raise TypeError("stop_event must provide is_set() and wait(timeout).")
        if on_health is not None and not callable(on_health):
            raise TypeError("on_health must be callable.")

        consecutive_errors = 0
        status = "running"

        def publish():
            if on_health is not None:
                try:
                    on_health(self.health)
                except Exception:
                    # Observability callbacks cannot stop notification delivery.
                    pass

        publish()
        while not stop_event.is_set():
            try:
                cycle = self.run_once()
                consecutive_errors = 0
                publish()
                if cycle.claimed == 0:
                    stop_event.wait(float(idle_interval_seconds))
            except Exception as exc:
                consecutive_errors += 1
                with self._lock:
                    previous = self._health
                    self._health = NotificationDeliveryHealth(
                        "degraded", previous.cycles + 1, previous.delivered,
                        previous.suppressed, previous.failed, _timestamp(),
                        type(exc).__name__,
                    )
                publish()
                if consecutive_errors >= max_consecutive_errors:
                    status = "stopped"
                    break
                delay = min(
                    float(error_backoff_max_seconds),
                    float(error_backoff_initial_seconds) * (2 ** min(consecutive_errors - 1, 10)),
                )
                stop_event.wait(delay)

        with self._lock:
            previous = self._health
            self._health = NotificationDeliveryHealth(
                "stopped", previous.cycles, previous.delivered,
                previous.suppressed, previous.failed, previous.last_finished_at,
                previous.last_error_code if status == "stopped" and consecutive_errors else None,
            )
            result = self._health
        publish()
        return result

    def run_once(self, *, now: datetime | None = None) -> NotificationDeliveryCycle:
        claimed = delivered = suppressed = failed = 0
        last_error = None
        for owner_id in self.owner_ids:
            item = self.store.claim_notification(
                owner_id=owner_id, lease_seconds=self.lease_seconds,
                max_attempts=self.max_attempts, now=now,
            )
            if item is None:
                continue
            claimed += 1
            destination_ref = None
            try:
                if self.preference_store is not None:
                    # One query binds consent to the exact authorized destination.
                    destination_ref = self.preference_store.enabled_destination_ref(
                        owner_id=owner_id, channel=self.channel,
                    )
                    consented = destination_ref is not None
                else:
                    consented = self.consent_for_owner(owner_id) is True
            except Exception:
                consented = False
            if consented and self.authorize_delivery is not None:
                try:
                    consented = self.authorize_delivery(
                        owner_id=owner_id,
                        category=item["category"],
                        subject=item["subject"],
                        notification_id=item["notification_id"],
                    ) is True
                except Exception:
                    consented = False
            if not consented:
                settled = self.store.settle_notification(
                    owner_id=owner_id, notification_id=item["notification_id"],
                    lease_token=item["lease_token"], delivered=False,
                    error=PermissionError("NotificationConsentRequired"),
                    max_attempts=1, now=now,
                )
                if settled:
                    suppressed += 1
                else:
                    failed += 1
                    last_error = "lease_settlement_rejected"
                continue
            try:
                # notification_id is the stable idempotency key. The adapter
                # must honor it across timeouts and worker lease recovery.
                result = self.deliver(
                    owner_id=owner_id,
                    channel=self.channel,
                    destination_ref=destination_ref,
                    notification_id=item["notification_id"],
                    category=item["category"],
                    subject=item["subject"],
                    message=item["message"],
                    idempotency_key=item["notification_id"],
                )
                if result is False:
                    raise RuntimeError("DeliveryNotAccepted")
            except PermanentNotificationDeliveryError as exc:
                settled = self.store.settle_notification(
                    owner_id=owner_id, notification_id=item["notification_id"],
                    lease_token=item["lease_token"], delivered=False, error=exc,
                    max_attempts=1, now=now,
                )
                failed += 1
                last_error = type(exc).__name__ if settled else "lease_settlement_rejected"
                continue
            except Exception as exc:
                settled = self.store.settle_notification(
                    owner_id=owner_id, notification_id=item["notification_id"],
                    lease_token=item["lease_token"], delivered=False, error=exc,
                    max_attempts=self.max_attempts, now=now,
                )
                failed += 1
                last_error = type(exc).__name__ if settled else "lease_settlement_rejected"
                continue
            settled = self.store.settle_notification(
                owner_id=owner_id, notification_id=item["notification_id"],
                lease_token=item["lease_token"], delivered=True,
                max_attempts=self.max_attempts, now=now,
            )
            if settled:
                delivered += 1
            else:
                # The adapter may already have accepted the message. It must
                # deduplicate a later lease attempt by notification_id.
                failed += 1
                last_error = "lease_settlement_rejected"

        cycle = NotificationDeliveryCycle(claimed, delivered, suppressed, failed)
        with self._lock:
            previous = self._health
            status = "degraded" if failed else "healthy"
            self._health = NotificationDeliveryHealth(
                status, previous.cycles + 1, previous.delivered + delivered,
                previous.suppressed + suppressed, previous.failed + failed,
                _timestamp(), last_error,
            )
        return cycle
