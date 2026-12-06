import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.workspace_oauth_refresh_alerts import (
    RefreshAlertThresholds, WorkspaceOAuthRefreshAlertService,
)
from automation.workspace_oauth_refresh_ledger import WorkspaceOAuthRefreshLedger
from automation.workspace_oauth_refresh_observability import WorkspaceOAuthRefreshObservability


class WorkspaceOAuthRefreshAlertTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [1000]
        self.actor = SimpleNamespace(user_id="operator")
        self.workspace = "ws-" + "e" * 24
        self.path = str(Path(self.temp.name) / "refresh.db")
        self.ledger = WorkspaceOAuthRefreshLedger(
            self.path,
            authorize=lambda actor, action, workspace: (
                actor is self.actor and workspace == self.workspace
                and action in {"integrations:read", "integrations:manage"}
            ),
            clock=lambda: self.now[0],
        )
        self.ledger.configure(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account", next_run_at=1000,
        )
        self.service = WorkspaceOAuthRefreshAlertService(
            observability=WorkspaceOAuthRefreshObservability(refresh_ledger=self.ledger),
            database_path=self.path,
            authorize=lambda actor, action, workspace: (
                actor is self.actor and workspace == self.workspace
                and action in {"integrations:read", "integrations:manage"}
            ),
            thresholds=RefreshAlertThresholds(stale_cycles=1, failed_24h=2, due_schedules=10),
            clock=lambda: self.now[0],
        )

    def test_alert_opens_once_and_resolves_when_condition_clears(self):
        cycle = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.now[0] += 60
        self.ledger.mark_stale(
            actor=self.actor, workspace_id=self.workspace, older_than_seconds=30,
        )
        self.assertEqual(self.service.evaluate(actor=self.actor, workspace_id=self.workspace),
                         {"opened": 1, "resolved": 0, "unchanged": 2})
        self.assertEqual(self.service.evaluate(actor=self.actor, workspace_id=self.workspace),
                         {"opened": 0, "resolved": 0, "unchanged": 3})
        self.ledger.resolve_stale(
            actor=self.actor, workspace_id=self.workspace, cycle_id=cycle,
        )
        self.assertEqual(self.service.evaluate(actor=self.actor, workspace_id=self.workspace),
                         {"opened": 0, "resolved": 1, "unchanged": 2})
        alerts = self.service.list_alerts(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["status"], "resolved")
        self.assertEqual(alerts[0]["alert_type"], "stale_cycles")
        events = self.service.list_events(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual([event["transition"] for event in reversed(events)], ["opened", "resolved"])
        import sqlite3
        with sqlite3.connect(self.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE workspace_oauth_refresh_alert_events SET transition='tampered'")

    def test_unauthorized_evaluation_and_read_are_denied(self):
        with self.assertRaises(PermissionError):
            self.service.evaluate(actor=object(), workspace_id=self.workspace)
        with self.assertRaises(PermissionError):
            self.service.list_alerts(actor=object(), workspace_id=self.workspace)

    def test_thresholds_are_bounded_and_strictly_typed(self):
        with self.assertRaises(ValueError):
            RefreshAlertThresholds(stale_cycles=True)
        with self.assertRaises(ValueError):
            RefreshAlertThresholds(failed_24h=0)

    def test_alert_history_is_bounded(self):
        with self.assertRaises(ValueError):
            self.service.list_alerts(actor=self.actor, workspace_id=self.workspace, limit=201)


if __name__ == "__main__":
    unittest.main()
