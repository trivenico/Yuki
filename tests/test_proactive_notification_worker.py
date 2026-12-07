import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core.proactive_alerts import ProactiveAlertStore
from automation.proactive_notification_worker import ProactiveNotificationWorker


class ProactiveNotificationWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = ProactiveAlertStore(Path(self.temp.name) / "alerts.sqlite")
        self.now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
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
        too_early = datetime(2026, 12, 7, 12, 9, 59, tzinfo=timezone.utc)
        self.assertEqual(worker.run_once(now=too_early).claimed, 0)
        later = datetime(2026, 12, 7, 12, 10, tzinfo=timezone.utc)
        second = worker.run_once(now=later)
        self.assertEqual(second.delivered, 1)
        self.assertEqual(attempts[0], attempts[1])
        history = self.store.notification_history(owner_id="owner-a")
        self.assertEqual(history[0]["attempts"], 2)
        self.assertEqual(history[0]["status"], "delivered")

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
