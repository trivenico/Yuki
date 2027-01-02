"""Standard-library regression coverage for proactive notification dispatch."""
from datetime import datetime, timedelta, timezone
import tempfile
import unittest
from pathlib import Path

from core.proactive_alerts import ProactiveAlertStore
from core.proactive_notification_dispatcher import ProactiveNotificationDispatcher


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += timedelta(seconds=seconds)


class ProactiveNotificationDispatcherTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ProactiveAlertStore(Path(self.tempdir.name) / "alerts.sqlite3")
        self.now = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)

    def tearDown(self):
        self.tempdir.cleanup()

    def record(self, owner="owner-a"):
        return self.store.observe(
            owner_id=owner, category="task.failed", subject="task-42",
            message="Task failed and needs review.", notifications_enabled=True,
            now=self.now,
        )

    def test_invalid_owner_is_rejected_before_preference_callback(self):
        self.record()
        preference_calls = []
        dispatcher = ProactiveNotificationDispatcher(
            self.store, lambda _event: True,
            notifications_enabled_for=lambda owner: preference_calls.append(owner) or True,
        )
        with self.assertRaises(ValueError):
            dispatcher.dispatch_one(owner_id="\\x00invalid")
        self.assertEqual(preference_calls, [])

    def test_owner_is_normalized_before_preference_callback(self):
        self.record(owner="owner-a")
        preference_calls = []
        dispatcher = ProactiveNotificationDispatcher(
            self.store, lambda _event: True,
            notifications_enabled_for=lambda owner: preference_calls.append(owner) or False,
        )
        result = dispatcher.dispatch_one(owner_id="  owner-a  ")
        self.assertEqual(result.status, "disabled")
        self.assertEqual(preference_calls, ["owner-a"])

    def test_disabled_preference_does_not_claim_or_deliver(self):
        self.record()
        calls = []
        dispatcher = ProactiveNotificationDispatcher(
            self.store, lambda event: calls.append(event) or True,
            notifications_enabled_for=lambda _owner: False,
        )
        self.assertEqual(dispatcher.dispatch_one(owner_id="owner-a").status, "disabled")
        self.assertEqual(calls, [])
        self.assertEqual(self.store.notification_history(owner_id="owner-a")[0]["status"], "pending")

    def test_preference_revoked_after_claim_releases_without_attempt(self):
        item = self.record()
        clock = Clock()
        states = iter([True, False])
        delivered = []
        dispatcher = ProactiveNotificationDispatcher(
            self.store, lambda event: delivered.append(event) or True,
            notifications_enabled_for=lambda _owner: next(states), clock=clock,
        )
        result = dispatcher.dispatch_one(owner_id="owner-a")
        self.assertEqual(result.status, "disabled")
        self.assertEqual(result.notification_id, item["notification_id"])
        self.assertEqual(delivered, [])
        history = self.store.notification_history(owner_id="owner-a")[0]
        self.assertEqual((history["status"], history["attempts"]), ("pending", 0))

    def test_delivery_success_hides_lease_and_records_outcome(self):
        item = self.record()
        delivered = []
        dispatcher = ProactiveNotificationDispatcher(
            self.store, lambda event: delivered.append(event) or True,
            notifications_enabled_for=lambda owner: owner == "owner-a", clock=Clock(),
        )
        result = dispatcher.dispatch_one(owner_id="owner-a")
        self.assertEqual(result.status, "delivered")
        self.assertEqual(result.notification_id, item["notification_id"])
        self.assertEqual(len(delivered), 1)
        self.assertNotIn("lease_token", delivered[0])
        history = self.store.notification_history(owner_id="owner-a")[0]
        self.assertEqual((history["status"], history["attempts"]), ("delivered", 1))
        self.assertIsNotNone(history["delivered_at"])

    def test_transport_failure_uses_backoff_and_redacts_exception_text(self):
        self.record()
        clock = Clock()
        def fail(_event):
            raise RuntimeError("private payload and secret token")
        dispatcher = ProactiveNotificationDispatcher(
            self.store, fail, notifications_enabled_for=lambda _owner: True,
            max_attempts=2, clock=clock,
        )
        first = dispatcher.dispatch_one(owner_id="owner-a")
        self.assertEqual(first.status, "retry_scheduled")
        history = self.store.notification_history(owner_id="owner-a")[0]
        self.assertEqual((history["status"], history["last_error_type"]), ("pending", "RuntimeError"))
        self.assertNotIn("secret", str(history))
        self.assertEqual(dispatcher.dispatch_one(owner_id="owner-a").status, "empty")
        clock.advance(5)
        second = dispatcher.dispatch_one(owner_id="owner-a")
        self.assertEqual(second.status, "retry_scheduled")
        history = self.store.notification_history(owner_id="owner-a")[0]
        self.assertEqual((history["status"], history["attempts"]), ("failed", 2))

    def test_only_true_transport_result_counts_as_delivery(self):
        self.record()
        dispatcher = ProactiveNotificationDispatcher(
            self.store, lambda _event: 1,
            notifications_enabled_for=lambda _owner: True, clock=Clock(),
        )
        self.assertEqual(dispatcher.dispatch_one(owner_id="owner-a").status, "retry_scheduled")
        self.assertEqual(self.store.notification_history(owner_id="owner-a")[0]["status"], "pending")

    def test_invalid_second_preference_releases_claim_and_fails_closed(self):
        self.record()
        states = iter([True, 1])
        dispatcher = ProactiveNotificationDispatcher(
            self.store, lambda _event: True,
            notifications_enabled_for=lambda _owner: next(states), clock=Clock(),
        )
        with self.assertRaises(ValueError):
            dispatcher.dispatch_one(owner_id="owner-a")
        history = self.store.notification_history(owner_id="owner-a")[0]
        self.assertEqual((history["status"], history["attempts"]), ("pending", 0))


if __name__ == "__main__":
    unittest.main()
