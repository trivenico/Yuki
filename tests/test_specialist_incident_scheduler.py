import tempfile
import unittest
from datetime import datetime, timezone
import threading
from pathlib import Path

from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.specialist_incident_scheduler import (
    SpecialistIncidentSchedulerWorker, SpecialistIncidentSchedulerDeployment,
)
from automation.specialist_incident_projector import SpecialistIncidentNotificationProjector
from automation.proactive_notification_worker import ProactiveNotificationWorker
from automation.agent_catalog import AgentManifestStore
from core.notification_preferences import NotificationPreferenceStore
from core.proactive_alerts import ProactiveAlertStore
from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore


class SpecialistIncidentSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SpecialistToolAuditStore(
            str(Path(self.tmp.name) / "audit.sqlite3")
        )
        self.now = datetime(2026, 12, 7, 8, tzinfo=timezone.utc)
        self.store.configure_incident_scan_schedule(
            enabled=True, interval_seconds=3600, now=self.now,
        )
        self.worker = SpecialistIncidentSchedulerWorker(
            self.store, worker_id="incident-scan-worker",
        )

    def test_worker_rejects_a_second_deployment_owner(self):
        class Adapter:
            def create_stop_event(self):
                return threading.Event()
            def create_ready_event(self):
                return threading.Event()
            def start(self, target, *, stop_event, ready_event, worker_id):
                raise AssertionError("constructor must not start a process")

        adapter = Adapter()
        first = SpecialistIncidentSchedulerDeployment(self.worker, adapter)
        self.assertIs(first.worker, self.worker)
        with self.assertRaisesRegex(
            ValueError, "already_has_deployment",
        ):
            SpecialistIncidentSchedulerDeployment(self.worker, adapter)

    def test_worker_runs_due_scan_and_persists_next_run(self):
        result = self.worker.run_once(now=self.now)
        self.assertEqual(result.state, "completed")
        schedule = self.store.get_incident_scan_schedule()
        self.assertEqual(schedule["last_run_at"], self.now.isoformat())
        self.assertEqual(schedule["next_run_at"],
                         datetime(2026, 12, 7, 9, tzinfo=timezone.utc).isoformat())
        self.assertEqual(self.worker.health["completed_cycles"], 1)
        self.assertEqual(self.worker.run_once(now=self.now).state, "not_due")

    def test_worker_passes_its_clock_to_incident_evaluation(self):
        original = self.store.evaluate_reliability_incidents
        observed = {}

        def capture(*, now=None):
            observed["now"] = now
            return original(now=now)

        self.store.evaluate_reliability_incidents = capture
        result = self.worker.run_once(now=self.now)
        self.assertEqual(result.state, "completed")
        self.assertEqual(observed["now"], self.now)

    def test_worker_records_failure_and_schedules_retry(self):
        def fail(*, now=None):
            raise RuntimeError("provider payload must not escape")
        self.store.evaluate_reliability_incidents = fail
        result = self.worker.run_once(now=self.now)
        self.assertEqual(result.state, "retry_scheduled")
        schedule = self.store.get_incident_scan_schedule()
        self.assertEqual(schedule["consecutive_failures"], 1)
        self.assertEqual(schedule["next_run_at"],
                         datetime(2026, 12, 7, 8, 1, tzinfo=timezone.utc).isoformat())
        self.assertEqual(self.worker.health["last_error_code"], "RuntimeError")

    def test_worker_supervises_projector_and_bounded_dispatcher(self):
        root = Path(self.tmp.name)
        alerts = ProactiveAlertStore(root / "alerts.sqlite3")
        subscriptions = SpecialistIncidentSubscriptionStore(root / "subscriptions.sqlite3")
        manifests = AgentManifestStore(root / "manifests.sqlite3")
        preferences = NotificationPreferenceStore(root / "preferences.sqlite3")
        projector = SpecialistIncidentNotificationProjector(
            audit_store=self.store, subscription_store=subscriptions,
            manifest_store=manifests, preference_store=preferences,
            alert_store=alerts,
        )
        deliveries = []
        dispatcher = ProactiveNotificationWorker(
            alerts, owner_ids=("owner-a",),
            preference_store=preferences,
            deliver=lambda **kwargs: deliveries.append(kwargs) or True,
            worker_id="incident-dispatch",
        )
        worker = SpecialistIncidentSchedulerWorker(
            self.store, worker_id="incident-scan-worker",
            notification_projector=projector, notification_worker=dispatcher,
        )
        cycle = worker.run_once(now=self.now)
        self.assertEqual(cycle.state, "completed")
        self.assertEqual(cycle.projected, 0)
        self.assertEqual(cycle.dispatched, 0)
        self.assertEqual(worker.health["notification_pipeline"], {
            "configured": True, "projector": "enabled", "dispatcher": "enabled",
            "owner_batch_size": 1,
        })
        self.assertEqual(deliveries, [])

    def test_worker_rejects_partial_notification_pipeline(self):
        root = Path(self.tmp.name)
        projector = SpecialistIncidentNotificationProjector(
            audit_store=self.store,
            subscription_store=SpecialistIncidentSubscriptionStore(root / "partial-subscriptions.sqlite3"),
            manifest_store=AgentManifestStore(root / "partial-manifests.sqlite3"),
            preference_store=NotificationPreferenceStore(root / "partial-preferences.sqlite3"),
            alert_store=ProactiveAlertStore(root / "partial-alerts.sqlite3"),
        )
        with self.assertRaisesRegex(ValueError, "configured together"):
            SpecialistIncidentSchedulerWorker(
                self.store, worker_id="incident-scan-worker",
                notification_projector=projector,
            )

    def test_worker_requires_valid_store_and_worker_id(self):
        with self.assertRaises(TypeError):
            SpecialistIncidentSchedulerWorker(object(), worker_id="x")
        with self.assertRaises(ValueError):
            SpecialistIncidentSchedulerWorker(self.store, worker_id=" ")


if __name__ == "__main__":
    unittest.main()
