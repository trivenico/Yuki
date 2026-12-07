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


class ProactiveNotificationWorker:
    """Deliver only explicitly consented alerts for configured owners."""

    def __init__(
        self,
        store: ProactiveAlertStore,
        *,
        owner_ids: Iterable[str],
        consent_for_owner: Callable[[str], bool],
        deliver: Callable[..., object],
        worker_id: str,
        lease_seconds: int = 60,
        max_attempts: int = 5,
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
        if not callable(consent_for_owner) or not callable(deliver):
            raise TypeError("consent_for_owner and deliver must be callable.")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be between 1 and 300.")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20.")
        self.store = store
        self.owner_ids = owners
        self.consent_for_owner = consent_for_owner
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
            try:
                consented = self.consent_for_owner(owner_id) is True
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
                    notification_id=item["notification_id"],
                    category=item["category"],
                    subject=item["subject"],
                    message=item["message"],
                    idempotency_key=item["notification_id"],
                )
                if result is False:
                    raise RuntimeError("DeliveryNotAccepted")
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
