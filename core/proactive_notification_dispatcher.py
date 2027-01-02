"""Consent-rechecked dispatcher for the durable proactive notification outbox.

The host owns scheduling and the delivery transport. Delivery is at-least-once:
transports should use notification_id as their idempotency key because a
process can fail after remote acceptance but before local settlement.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from core.proactive_alerts import ProactiveAlertStore


@dataclass(frozen=True)
class DeliveryResult:
    notification_id: str | None
    status: str


class ProactiveNotificationDispatcher:
    """Dispatch at most one owner-scoped notification per host invocation."""

    def __init__(
        self,
        store: ProactiveAlertStore,
        deliver: Callable[[dict], bool],
        *,
        notifications_enabled_for: Callable[[str], bool],
        max_attempts: int = 5,
        lease_seconds: int = 60,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(store, ProactiveAlertStore):
            raise TypeError("store must be a ProactiveAlertStore.")
        if not callable(deliver):
            raise TypeError("deliver must be callable.")
        if not callable(notifications_enabled_for):
            raise TypeError("notifications_enabled_for must be callable.")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be between 1 and 300.")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable.")
        self._store = store
        self._deliver = deliver
        self._notifications_enabled_for = notifications_enabled_for
        self._max_attempts = max_attempts
        self._lease_seconds = lease_seconds
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @staticmethod
    def _validate_owner_id(owner_id: str) -> str:
        """Validate owner identity before passing it to host callbacks."""
        if (
            not isinstance(owner_id, str)
            or not owner_id.strip()
            or len(owner_id) > 200
            or "\\x00" in owner_id
        ):
            raise ValueError("owner_id must be non-empty bounded text.")
        return owner_id.strip()

    def dispatch_one(self, *, owner_id: str) -> DeliveryResult:
        """Deliver one event after two consent checks and settle its lease."""
        owner_id = self._validate_owner_id(owner_id)
        enabled = self._notifications_enabled_for(owner_id)
        if type(enabled) is not bool:
            raise ValueError("notification preference resolver must return boolean.")
        if not enabled:
            return DeliveryResult(notification_id=None, status="disabled")

        claimed_at = self._clock()
        event = self._store.claim_notification(
            owner_id=owner_id,
            lease_seconds=self._lease_seconds,
            max_attempts=self._max_attempts,
            now=claimed_at,
        )
        if event is None:
            return DeliveryResult(notification_id=None, status="empty")

        notification_id = event["notification_id"]
        lease_token = event["lease_token"]

        # Never expose the internal lease token to an external transport.
        public_event = {
            key: event[key]
            for key in ("notification_id", "category", "subject", "message", "attempt")
        }

        # Consent can be revoked after claim. Recheck immediately before the
        # external side effect and release only this exact, still-live lease.
        try:
            enabled = self._notifications_enabled_for(owner_id)
        except Exception:
            self._store.release_notification(
                owner_id=owner_id,
                notification_id=notification_id,
                lease_token=lease_token,
                now=self._clock(),
            )
            raise
        if type(enabled) is not bool:
            self._store.release_notification(
                owner_id=owner_id,
                notification_id=notification_id,
                lease_token=lease_token,
                now=self._clock(),
            )
            raise ValueError("notification preference resolver must return boolean.")
        if not enabled:
            released = self._store.release_notification(
                owner_id=owner_id,
                notification_id=notification_id,
                lease_token=lease_token,
                now=self._clock(),
            )
            return DeliveryResult(
                notification_id=notification_id,
                status="disabled" if released else "lease_lost",
            )

        try:
            delivered = self._deliver(public_event)
            if delivered is not True:
                raise RuntimeError("delivery transport did not confirm success")
        except Exception as exc:
            settled = self._store.settle_notification(
                owner_id=owner_id,
                notification_id=notification_id,
                lease_token=lease_token,
                delivered=False,
                error=exc,
                max_attempts=self._max_attempts,
                now=self._clock(),
            )
            return DeliveryResult(
                notification_id=notification_id,
                status="retry_scheduled" if settled else "lease_lost",
            )

        settled = self._store.settle_notification(
            owner_id=owner_id,
            notification_id=notification_id,
            lease_token=lease_token,
            delivered=True,
            max_attempts=self._max_attempts,
            now=self._clock(),
        )
        return DeliveryResult(
            notification_id=notification_id,
            status="delivered" if settled else "lease_lost",
        )
