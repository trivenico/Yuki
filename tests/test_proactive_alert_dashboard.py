"""Tests for explicit proactive alert dashboard views."""
import tempfile
import unittest
from pathlib import Path

from types import SimpleNamespace

from core.proactive_alerts import ProactiveAlertStore
from core.proactive_task_events import ProactiveTaskEventMonitor
from ui.proactive_views import render_proactive_alerts, scan_proactive_task_events, transition_proactive_alert


class ProactiveAlertDashboardTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ProactiveAlertStore(Path(self.tempdir.name) / "alerts.sqlite3")
        self.alert = self.store.observe(
            owner_id="owner-a", category="task.failed", subject="task-42",
            message="Sensitive task detail.", notifications_enabled=False,
        )
        self.permissions = {
            "proactive_alerts:read": True,
            "proactive_alerts:manage": True,
            "proactive_alerts:scan": True,
        }

    def tearDown(self):
        self.tempdir.cleanup()

    def authorize(self, actor, action):
        return actor == "owner-a" and self.permissions.get(action, False)

    def test_listing_is_owner_scoped_and_metadata_only(self):
        rendered = render_proactive_alerts(
            self.store, "owner-a", authorize=self.authorize,
        )
        self.assertIn(self.alert["fingerprint"], rendered)
        self.assertIn("task.failed", rendered)
        self.assertNotIn("Sensitive task detail.", rendered)
        self.assertEqual(
            render_proactive_alerts(self.store, "owner-b", authorize=self.authorize),
            "No proactive alerts.",
        )

    def test_listing_fails_closed_without_read_permission(self):
        self.permissions["proactive_alerts:read"] = False
        with self.assertRaises(PermissionError):
            render_proactive_alerts(self.store, "owner-a", authorize=self.authorize)

    def test_explicit_scan_is_authorized_bounded_and_notification_free(self):
        class TaskRuntime:
            def list_task_summaries(inner, *, actor_id, limit):
                self.assertEqual(actor_id, "owner-a")
                self.assertLessEqual(limit, 100)
                return [SimpleNamespace(task_id="task-99")]
            def recent_events(inner, *, actor_id, task_id, limit):
                self.assertEqual((actor_id, task_id), ("owner-a", "task-99"))
                return [SimpleNamespace(kind="task.failed", sequence=3)]

        monitor = ProactiveTaskEventMonitor(
            TaskRuntime(), self.store, notifications_enabled_for=lambda _owner: False,
        )
        result = scan_proactive_task_events(
            monitor, "owner-a", authorize=self.authorize,
        )
        self.assertIn("alerts_created=1", result)
        self.assertIn("notifications_queued=0", result)
        self.assertEqual(len(self.store.recent(owner_id="owner-a")), 2)
        self.assertEqual(self.store.notification_history(owner_id="owner-a"), [])

    def test_scan_requires_distinct_permission(self):
        monitor = ProactiveTaskEventMonitor(
            SimpleNamespace(
                list_task_summaries=lambda **kwargs: [],
                recent_events=lambda **kwargs: [],
            ),
            self.store, notifications_enabled_for=lambda _owner: False,
        )
        self.permissions["proactive_alerts:scan"] = False
        with self.assertRaises(PermissionError):
            scan_proactive_task_events(
                monitor, "owner-a", authorize=self.authorize,
            )

    def test_transitions_require_confirmation_authorization_and_version(self):
        with self.assertRaises(ValueError):
            transition_proactive_alert(
                self.store, "owner-a", "ack", self.alert["fingerprint"],
                expected_version=1, confirmation="yes", authorize=self.authorize,
            )
        with self.assertRaises(PermissionError):
            transition_proactive_alert(
                self.store, "owner-a", "ack", self.alert["fingerprint"],
                expected_version=1, confirmation="ACKNOWLEDGE",
                authorize=lambda actor, action: False,
            )
        result = transition_proactive_alert(
            self.store, "owner-a", "ack", self.alert["fingerprint"],
            expected_version=1, confirmation="ACKNOWLEDGE", authorize=self.authorize,
        )
        self.assertIn("acknowledged", result)
        with self.assertRaisesRegex(ValueError, "version_conflict"):
            transition_proactive_alert(
                self.store, "owner-a", "resolve", self.alert["fingerprint"],
                expected_version=1, confirmation="RESOLVE", authorize=self.authorize,
            )


if __name__ == "__main__":
    unittest.main()
