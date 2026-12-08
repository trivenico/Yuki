"""Idempotent projection of specialist incident events into owner outboxes.

This component never sends messages. A host dispatcher remains responsible for
claiming outbox entries, resolving trusted destinations, and handling providers.
Run one projector per database; SQLite storage is single-host only.
"""
from __future__ import annotations

from datetime import datetime

from automation.agent_catalog import AgentManifestStore
from automation.specialist_tool_audit import SpecialistToolAuditStore
from core.notification_preferences import NotificationPreferenceStore
from core.proactive_alerts import ProactiveAlertStore
from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore

_PROJECTION_NAME = "specialist_incident_notifications"


class SpecialistIncidentNotificationProjector:
    """Project lifecycle events for opted-in, currently authorized owners."""

    def __init__(
        self,
        *,
        audit_store: SpecialistToolAuditStore,
        subscription_store: SpecialistIncidentSubscriptionStore,
        manifest_store: AgentManifestStore,
        preference_store: NotificationPreferenceStore,
        alert_store: ProactiveAlertStore,
    ):
        expected = (
            (audit_store, SpecialistToolAuditStore, "audit_store"),
            (subscription_store, SpecialistIncidentSubscriptionStore, "subscription_store"),
            (manifest_store, AgentManifestStore, "manifest_store"),
            (preference_store, NotificationPreferenceStore, "preference_store"),
            (alert_store, ProactiveAlertStore, "alert_store"),
        )
        for value, kind, name in expected:
            if not isinstance(value, kind):
                raise TypeError(f"{name} must be a {kind.__name__}")
        self.audit_store = audit_store
        self.subscription_store = subscription_store
        self.manifest_store = manifest_store
        self.preference_store = preference_store
        self.alert_store = alert_store

    def run_once(self, *, limit: int = 100, now: datetime | None = None) -> dict:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        cursor = self.alert_store.projection_cursor(projection_name=_PROJECTION_NAME)
        events = self.audit_store.list_incident_transitions(
            after_event_id=cursor, limit=limit,
        )
        projected = 0
        skipped_unsubscribed = 0
        skipped_no_consent = 0
        deduplicated = 0
        for event in events:
            owners = self.subscription_store.authorized_subscribers_for_agent(
                agent_id=event["agent_id"],
                authorization_check=self.manifest_store.owner_can_observe_agent,
            )
            for owner_id in owners:
                if not self.preference_store.is_enabled(
                    owner_id=owner_id, channel="in_app",
                ):
                    skipped_no_consent += 1
                    continue
                inserted = self.alert_store.enqueue_incident_event(
                    owner_id=owner_id, event=event, now=now,
                )
                if inserted:
                    projected += 1
                else:
                    deduplicated += 1
            if not owners:
                skipped_unsubscribed += 1
            # Advance only after every eligible owner for this event has been
            # evaluated. A crash before this point safely replays via event ID
            # deduplication in the outbox.
            self.alert_store.advance_projection_cursor(
                projection_name=_PROJECTION_NAME,
                after_event_id=event["event_id"],
                now=now,
            )
        return {
            "events_seen": len(events),
            "notifications_enqueued": projected,
            "notifications_deduplicated": deduplicated,
            "events_without_authorized_subscribers": skipped_unsubscribed,
            "owner_channel_consents_missing": skipped_no_consent,
            "last_event_id": events[-1]["event_id"] if events else cursor,
            "has_more": len(events) == limit,
        }
