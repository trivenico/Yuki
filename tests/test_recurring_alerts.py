import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.recurring_alerts import RecurringAlertService, RecurringAlertThresholds
from automation.recurring_job_store import RecurringJobStore


class RecurringAlertServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [10_000]
        self.actor = SimpleNamespace(user_id="alert-owner")
        self.workspace = "ws-" + "a" * 24
        self.allowed = True
        self.authorize = lambda actor, action, workspace: (
            self.allowed and actor is self.actor and workspace == self.workspace
            and action in {"automation:manage", "automation:read", "automation:run",
                           "workspace:audit:read"}
        )
        self.path = str(Path(self.temp.name) / "recurring.sqlite")
        self.store = RecurringJobStore(
            self.path, authorize=self.authorize,
            allowed_task_types={"research.brief"}, clock=lambda: self.now[0],
        )
        self.alerts = RecurringAlertService(
            store=self.store, database_path=self.path, authorize=self.authorize,
            thresholds=RecurringAlertThresholds(stale_running=1, failed_24h=1, due_schedules=10),
            clock=lambda: self.now[0],
        )

    def create(self):
        return self.store.create_schedule(
            actor=self.actor, workspace_id=self.workspace, task_type="research.brief",
            input_data={"topic": "alerting"}, interval_seconds=3600,
            first_run_at=self.now[0] + 60, idempotency_key="alert-schedule",
        )

    def test_failure_alert_opens_deduplicates_and_resolves_from_durable_history(self):
        self.create()
        self.now[0] += 60
        occurrence = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)[0]
        self.assertTrue(self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=occurrence.occurrence_id, lease_token=occurrence.lease_token,
            status="failed", outcome_category="handler_failed",
        ))
        first = self.alerts.evaluate(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(first, {"opened": 1, "resolved": 0, "updated": 0})
        replay = self.alerts.evaluate(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(replay, {"opened": 0, "resolved": 0, "updated": 1})
        active = self.alerts.list_alerts(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["alert_type"], "failed_24h")
        self.now[0] += 86_402
        resolved = self.alerts.evaluate(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(resolved["resolved"], 1)
        events = self.alerts.list_events(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual({event["transition"] for event in events}, {"opened", "resolved"})

    def test_stale_lease_alert_is_a_signal_and_does_not_change_execution(self):
        self.create()
        self.now[0] += 60
        occurrence = self.store.claim_due(
            actor=self.actor, workspace_id=self.workspace, lease_seconds=10,
        )[0]
        self.now[0] += 11
        result = self.alerts.evaluate(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(result["opened"], 1)
        stale = self.store.list_stale_occurrences(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual(stale[0]["occurrence_id"], occurrence.occurrence_id)
        self.assertEqual(stale[0]["status"], "running")

    def test_due_schedule_threshold_is_configurable(self):
        self.create()
        alerts = RecurringAlertService(
            store=self.store, database_path=self.path, authorize=self.authorize,
            thresholds=RecurringAlertThresholds(stale_running=10, failed_24h=10, due_schedules=1),
            clock=lambda: self.now[0],
        )
        self.now[0] += 60
        result = alerts.evaluate(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(result["opened"], 1)
        rows = alerts.list_alerts(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(rows[0]["alert_type"], "due_schedules")
        self.assertEqual(rows[0]["threshold"], 1)

    def test_alert_reads_and_evaluation_require_workspace_authorization(self):
        self.allowed = False
        with self.assertRaises(PermissionError):
            self.alerts.evaluate(actor=self.actor, workspace_id=self.workspace)
        with self.assertRaises(PermissionError):
            self.alerts.list_alerts(actor=self.actor, workspace_id=self.workspace)
        with self.assertRaises(PermissionError):
            self.alerts.list_events(actor=self.actor, workspace_id=self.workspace)

    def test_alert_events_are_append_only(self):
        self.create()
        self.now[0] += 60
        occurrence = self.store.claim_due(actor=self.actor, workspace_id=self.workspace)[0]
        self.store.finish(
            actor=self.actor, workspace_id=self.workspace,
            occurrence_id=occurrence.occurrence_id, lease_token=occurrence.lease_token,
            status="failed", outcome_category="handler_failed",
        )
        self.alerts.evaluate(actor=self.actor, workspace_id=self.workspace)
        with sqlite3.connect(self.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE recurring_alert_events SET transition='resolved'")
