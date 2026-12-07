import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.proactive_alerts import ProactiveAlertStore
from core.notification_preferences import NotificationPreferenceStore
from automation.proactive_notification_worker import (
    PermanentNotificationDeliveryError, ProactiveNotificationWorker,
    SpecialistIncidentDeliveryAuthorizer,
)
from automation.agent_catalog import AgentManifestStore
from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore


class ProactiveNotificationWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = ProactiveAlertStore(Path(self.temp.name) / "alerts.sqlite")
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.preferences = NotificationPreferenceStore(Path(self.temp.name) / "preferences.sqlite")
        self.store.observe(
            owner_id="owner-a", category="provider_circuit_open",
            subject="provider-a", message="Provider circuit is open.",
            notifications_enabled=True, now=self.now,
        )

    def tearDown(self):
        self.temp.cleanup()

    def worker(self, *, consent=True, deliver=None):
        return ProactiveNotificationWorker(
            self.store, owner_ids=("owner-a",),
            consent_for_owner=lambda owner: consent,
            deliver=deliver or (lambda **kwargs: True),
            worker_id="notification-worker",
        )

    def test_notification_operations_reports_expired_leases_without_mutating_them(self):
        item = self.store.claim_notification(
            owner_id="owner-a", lease_seconds=10, now=self.now,
        )
        later = datetime(2026, 12, 7, 12, 0, 11, tzinfo=timezone.utc)
        metrics = self.store.notification_operations(now=later)
        self.assertEqual(metrics["counts_by_status"]["claimed"], 1)
        self.assertEqual(metrics["expired_leases"], 1)
        self.assertEqual(metrics["active_leases"], 0)
        self.assertEqual(metrics["expired_lease_semantics"], "uncertain_provider_outcome")
        self.assertEqual(
            self.store.notification_history(owner_id="owner-a")[0]["status"], "claimed",
        )
        # An expired claim may have reached the provider. It is not
        # automatically reclaimed or replayed by the dispatcher.
        self.assertIsNone(self.store.claim_notification(owner_id="owner-a", now=later))
        self.assertEqual(item["attempt"], 1)

    def test_delivers_with_stable_idempotency_key_and_records_receipt(self):
        calls = []
        def deliver(**kwargs):
            calls.append(kwargs)
            return {"accepted": True}
        worker = self.worker(deliver=deliver)
        cycle = worker.run_once(now=self.now)
        self.assertEqual(cycle.claimed, 1)
        self.assertEqual(cycle.delivered, 1)
        self.assertEqual(calls[0]["notification_id"], calls[0]["idempotency_key"])
        history = self.store.notification_history(owner_id="owner-a")
        self.assertEqual(history[0]["status"], "delivered")
        self.assertEqual(history[0]["attempts"], 1)
        self.assertIsNotNone(history[0]["delivered_at"])

    def test_missing_consent_suppresses_without_delivery_or_retry(self):
        calls = []
        worker = self.worker(consent=False, deliver=lambda **kwargs: calls.append(kwargs))
        cycle = worker.run_once(now=self.now)
        self.assertEqual(cycle.suppressed, 1)
        self.assertEqual(calls, [])
        history = self.store.notification_history(owner_id="owner-a")
        self.assertEqual(history[0]["status"], "failed")
        self.assertEqual(history[0]["attempts"], 1)
        self.assertEqual(worker.run_once(now=self.now).claimed, 0)

    def test_consent_resolver_error_fails_closed(self):
        worker = ProactiveNotificationWorker(
            self.store, owner_ids=("owner-a",),
            consent_for_owner=lambda owner: (_ for _ in ()).throw(RuntimeError("secret")),
            deliver=lambda **kwargs: self.fail("delivery must not run"),
            worker_id="notification-worker",
        )
        cycle = worker.run_once(now=self.now)
        self.assertEqual(cycle.suppressed, 1)

    def test_transient_delivery_failure_is_bounded_and_retryable(self):
        attempts = []
        def deliver(**kwargs):
            attempts.append(kwargs["idempotency_key"])
            if len(attempts) == 1:
                raise TimeoutError("provider response was lost")
            return True
        worker = self.worker(deliver=deliver)
        first = worker.run_once(now=self.now)
        self.assertEqual(first.failed, 1)
        history = self.store.notification_history(owner_id="owner-a")
        self.assertEqual(history[0]["status"], "pending")
        self.assertEqual(worker.run_once(now=self.now).claimed, 0)
        too_early = datetime(2026, 12, 7, 12, 0, 9, tzinfo=timezone.utc)
        self.assertEqual(worker.run_once(now=too_early).claimed, 0)
        later = datetime(2026, 12, 7, 12, 0, 10, tzinfo=timezone.utc)
        second = worker.run_once(now=later)
        self.assertEqual(second.delivered, 1)
        self.assertEqual(attempts[0], attempts[1])
        history = self.store.notification_history(owner_id="owner-a")
        self.assertEqual(history[0]["attempts"], 2)
        self.assertEqual(history[0]["status"], "delivered")

    def test_supervised_lifecycle_stops_cooperatively_after_health_callback(self):
        import threading
        stop = threading.Event()
        self.store.observe(
            owner_id="owner-a", category="worker_lifecycle", subject="test",
            message="Worker lifecycle test notification.", notifications_enabled=True,
            cooldown_seconds=0, now=datetime.now(timezone.utc),
        )
        worker = self.worker()
        snapshots = []
        def publish(snapshot):
            snapshots.append(snapshot)
            if snapshot.cycles >= 1:
                stop.set()
        result = worker.run_forever(
            stop, idle_interval_seconds=0.05, on_health=publish,
        )
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.delivered, 1)
        self.assertGreaterEqual(len(snapshots), 2)

    def test_supervised_lifecycle_stops_after_bounded_consecutive_errors(self):
        class StopSignal:
            def __init__(self):
                self.waits = 0
            def is_set(self):
                return False
            def wait(self, timeout):
                self.waits += 1
                return False
        stop = StopSignal()
        worker = self.worker()
        def fail_claim(**kwargs):
            raise OSError("private database detail")
        worker.store.claim_notification = fail_claim
        result = worker.run_forever(
            stop, error_backoff_initial_seconds=0.05,
            error_backoff_max_seconds=0.05, max_consecutive_errors=2,
        )
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.last_error_code, "OSError")
        self.assertEqual(stop.waits, 1)

    def test_permanent_delivery_failure_is_not_retried(self):
        calls = []
        def deliver(**kwargs):
            calls.append(kwargs)
            raise PermanentNotificationDeliveryError("channel is permanently unavailable")
        worker = self.worker(deliver=deliver)
        cycle = worker.run_once(now=self.now)
        self.assertEqual(cycle.failed, 1)
        self.assertEqual(len(calls), 1)
        history = self.store.notification_history(owner_id="owner-a")
        self.assertEqual(history[0]["status"], "failed")
        self.assertEqual(history[0]["attempts"], 1)
        self.assertEqual(worker.run_once(now=self.now).claimed, 0)


    def test_persistent_preference_gates_delivery_and_supplies_authorized_channel(self):
        self.preferences.bind_authorized_channel(
            owner_id="owner-a", channel="email", destination_ref="mailbox:verified",
            now=self.now,
        )
        calls = []
        worker = ProactiveNotificationWorker(
            self.store, owner_ids=("owner-a",), consent_for_owner=lambda owner: True,
            deliver=lambda **kwargs: calls.append(kwargs) or True,
            worker_id="notification-worker", preference_store=self.preferences,
            channel="email",
        )
        suppressed = worker.run_once(now=self.now)
        self.assertEqual(suppressed.suppressed, 1)
        self.assertEqual(calls, [])
        self.preferences.set_enabled(
            owner_id="owner-a", channel="email", enabled=True, now=self.now,
        )
        self.store.observe(
            owner_id="owner-a", category="provider_failures", subject="provider-b",
            message="Provider has failures.", notifications_enabled=True,
            cooldown_seconds=0, now=self.now,
        )
        delivered = worker.run_once(now=self.now)
        self.assertEqual(delivered.delivered, 1)
        self.assertEqual(calls[0]["channel"], "email")
        self.assertEqual(calls[0]["destination_ref"], "mailbox:verified")

    def test_preference_store_missing_binding_fails_closed(self):
        worker = ProactiveNotificationWorker(
            self.store, owner_ids=("owner-a",), consent_for_owner=lambda owner: True,
            deliver=lambda **kwargs: self.fail("must not deliver without binding"),
            worker_id="notification-worker", preference_store=self.preferences,
            channel="push",
        )
        self.assertEqual(worker.run_once(now=self.now).suppressed, 1)

    def test_specialist_incident_delivery_rechecks_subscription_and_manifest(self):
        catalog = AgentManifestStore(Path(self.temp.name) / "catalog.sqlite")
        subscriptions = SpecialistIncidentSubscriptionStore(
            Path(self.temp.name) / "subscriptions.sqlite",
        )
        manifest = {
            "agent_id": "research-specialist", "name": "Research Specialist",
            "version": "1.0.0", "capabilities": ["research"],
            "action": "emit", "permissions": [],
        }
        submitted = catalog.submit(owner_id="owner-a", manifest=manifest, now=self.now)
        catalog.review(
            reviewer_id="admin", agent_id="research-specialist", version="1.0.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        subscriptions.set_subscription(
            owner_id="owner-a", agent_id="research-specialist", enabled=True, now=self.now,
        )
        self.preferences.bind_authorized_channel(
            owner_id="owner-a", channel="in_app", destination_ref="inapp:owner-a",
            now=self.now,
        )
        self.preferences.set_enabled(
            owner_id="owner-a", channel="in_app", enabled=True, now=self.now,
        )
        incident_store = ProactiveAlertStore(Path(self.temp.name) / "incident-alerts.sqlite")
        event = {
            "event_id": "incident-event-1", "agent_id": "research-specialist",
            "transition": "opened", "severity": "degradation",
        }
        self.assertTrue(incident_store.enqueue_incident_event(
            owner_id="owner-a", event=event, now=self.now,
        ))
        authorizer = SpecialistIncidentDeliveryAuthorizer(
            subscription_store=subscriptions, manifest_store=catalog,
        )
        calls = []
        worker = ProactiveNotificationWorker(
            incident_store, owner_ids=("owner-a",), deliver=lambda **kwargs: calls.append(kwargs) or True,
            worker_id="incident-worker", preference_store=self.preferences,
            authorize_delivery=authorizer,
        )
        delivered = worker.run_once(now=self.now)
        self.assertEqual(delivered.delivered, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["category"], "specialist_incident")

    def test_revoked_specialist_manifest_suppresses_queued_delivery(self):
        catalog = AgentManifestStore(Path(self.temp.name) / "revoked-catalog.sqlite")
        subscriptions = SpecialistIncidentSubscriptionStore(
            Path(self.temp.name) / "revoked-subscriptions.sqlite",
        )
        manifest = {
            "agent_id": "research-specialist", "name": "Research Specialist",
            "version": "1.0.0", "capabilities": ["research"],
            "action": "emit", "permissions": [],
        }
        submitted = catalog.submit(owner_id="owner-a", manifest=manifest, now=self.now)
        catalog.review(
            reviewer_id="admin", agent_id="research-specialist", version="1.0.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        subscriptions.set_subscription(
            owner_id="owner-a", agent_id="research-specialist", enabled=True, now=self.now,
        )
        self.preferences.bind_authorized_channel(
            owner_id="owner-a", channel="in_app", destination_ref="inapp:owner-a",
            now=self.now,
        )
        self.preferences.set_enabled(
            owner_id="owner-a", channel="in_app", enabled=True, now=self.now,
        )
        incident_store = ProactiveAlertStore(Path(self.temp.name) / "revoked-alerts.sqlite")
        self.assertTrue(incident_store.enqueue_incident_event(
            owner_id="owner-a",
            event={"event_id": "incident-event-2", "agent_id": "research-specialist",
                   "transition": "opened", "severity": "degradation"},
            now=self.now,
        ))
        catalog.revoke(
            reviewer_id="admin", agent_id="research-specialist", version="1.0.0",
            expected_digest=submitted["digest"], now=self.now,
        )
        calls = []
        worker = ProactiveNotificationWorker(
            incident_store, owner_ids=("owner-a",), deliver=lambda **kwargs: calls.append(kwargs) or True,
            worker_id="incident-worker", preference_store=self.preferences,
            authorize_delivery=SpecialistIncidentDeliveryAuthorizer(
                subscription_store=subscriptions, manifest_store=catalog,
            ),
        )
        cycle = worker.run_once(now=self.now)
        self.assertEqual(cycle.suppressed, 1)
        self.assertEqual(calls, [])

    def test_rejects_unbounded_or_invalid_owner_configuration(self):
        with self.assertRaises(ValueError):
            ProactiveNotificationWorker(
                self.store, owner_ids="owner-a",
                consent_for_owner=lambda owner: True,
                deliver=lambda **kwargs: True, worker_id="worker",
            )
        with self.assertRaises(ValueError):
            ProactiveNotificationWorker(
                self.store, owner_ids=tuple("owner-" + str(index) for index in range(501)),
                consent_for_owner=lambda owner: True,
                deliver=lambda **kwargs: True, worker_id="worker",
            )


if __name__ == "__main__":
    unittest.main()
