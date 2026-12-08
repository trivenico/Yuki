import tempfile
from contextlib import closing
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

from automation.agent_catalog import AgentManifestStore
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.specialist_incident_projector import SpecialistIncidentNotificationProjector
from core.notification_preferences import NotificationPreferenceStore
from core.proactive_alerts import ProactiveAlertStore
from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore


class SpecialistIncidentNotificationProjectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.audit = SpecialistToolAuditStore(str(root / "audit.sqlite"))
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.subscriptions = SpecialistIncidentSubscriptionStore(root / "subscriptions.sqlite")
        self.preferences = NotificationPreferenceStore(root / "preferences.sqlite")
        self.alerts = ProactiveAlertStore(root / "alerts.sqlite")
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
        manifest = {
            "agent_id": "research-specialist", "name": "Research Specialist",
            "version": "1.0.0", "capabilities": ["research"],
            "action": "emit", "permissions": [],
        }
        submitted = self.catalog.submit(owner_id="owner-a", manifest=manifest, now=self.now)
        self.catalog.review(
            reviewer_id="admin", agent_id="research-specialist", version="1.0.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        self.subscriptions.set_subscription(
            owner_id="owner-a", agent_id="research-specialist", enabled=True, now=self.now,
        )
        self.preferences.bind_authorized_channel(
            owner_id="owner-a", channel="in_app", destination_ref="inapp:owner-a",
            now=self.now,
        )
        self.projector = SpecialistIncidentNotificationProjector(
            audit_store=self.audit, subscription_store=self.subscriptions,
            manifest_store=self.catalog, preference_store=self.preferences,
            alert_store=self.alerts,
        )

    def tearDown(self):
        self.temp.cleanup()

    def add_event(self, *, agent_id="research-specialist", transition="opened"):
        event_id = str(uuid.uuid4())
        with closing(self.audit._connect()) as db, db:
            db.execute("""
                INSERT INTO specialist_incident_transitions
                    (event_id, incident_id, agent_id, transition, severity, occurred_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (event_id, str(uuid.uuid4()), agent_id, transition,
                  "degradation", self.now.isoformat()))
        return event_id

    def test_requires_explicit_in_app_consent_and_projects_once(self):
        event_id = self.add_event()
        result = self.projector.run_once(now=self.now)
        self.assertEqual(result["events_seen"], 1)
        self.assertEqual(result["notifications_enqueued"], 0)
        self.assertEqual(self.alerts.notification_history(owner_id="owner-a"), [])
        self.preferences.set_enabled(
            owner_id="owner-a", channel="in_app", enabled=True, now=self.now,
        )
        # The already-projected event is intentionally not replayed merely
        # because consent was enabled later.
        self.assertEqual(self.projector.run_once(now=self.now)["events_seen"], 0)
        self.add_event(transition="severity_changed")
        result = self.projector.run_once(now=self.now)
        self.assertEqual(result["notifications_enqueued"], 1)
        history = self.alerts.notification_history(owner_id="owner-a")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["category"], "specialist_incident")
        self.assertEqual(self.projector.run_once(now=self.now)["events_seen"], 0)
        self.assertEqual(len(self.alerts.notification_history(owner_id="owner-a")), 1)

    def test_revoked_manifest_removes_projection_eligibility(self):
        self.preferences.set_enabled(
            owner_id="owner-a", channel="in_app", enabled=True, now=self.now,
        )
        submitted = self.catalog.list(owner_id="owner-a", state="approved")[0]
        self.catalog.revoke(
            reviewer_id="admin", agent_id="research-specialist", version="1.0.0",
            expected_digest=submitted["digest"], now=self.now,
        )
        self.add_event()
        result = self.projector.run_once(now=self.now)
        self.assertEqual(result["notifications_enqueued"], 0)
        self.assertEqual(result["events_without_authorized_subscribers"], 1)

    def test_replay_after_cursor_write_failure_deduplicates_outbox_entry(self):
        self.preferences.set_enabled(
            owner_id="owner-a", channel="in_app", enabled=True, now=self.now,
        )
        self.add_event()
        original = self.alerts.advance_projection_cursor
        calls = {"count": 0}

        def fail_once(**kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated cursor failure")
            return original(**kwargs)

        self.alerts.advance_projection_cursor = fail_once
        with self.assertRaisesRegex(RuntimeError, "simulated cursor failure"):
            self.projector.run_once(now=self.now)
        self.assertEqual(len(self.alerts.notification_history(owner_id="owner-a")), 1)
        self.alerts.advance_projection_cursor = original
        replay = self.projector.run_once(now=self.now)
        self.assertEqual(replay["notifications_enqueued"], 0)
        self.assertEqual(replay["notifications_deduplicated"], 1)
        self.assertEqual(len(self.alerts.notification_history(owner_id="owner-a")), 1)

    def test_owner_without_channel_consent_is_not_enqueued(self):
        self.add_event()
        result = self.projector.run_once(now=self.now)
        self.assertEqual(result["owner_channel_consents_missing"], 1)
        self.assertEqual(self.alerts.notification_history(owner_id="owner-a"), [])


if __name__ == "__main__":
    unittest.main()
