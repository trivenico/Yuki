import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.workspace_oauth_refresh_ledger import WorkspaceOAuthRefreshLedger
from automation.workspace_oauth_refresh_observability import WorkspaceOAuthRefreshObservability


class WorkspaceOAuthRefreshObservabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [1000]
        self.actor = SimpleNamespace(user_id="owner")
        self.workspace = "ws-" + "c" * 24
        self.ledger = WorkspaceOAuthRefreshLedger(
            str(Path(self.temp.name) / "ledger.db"),
            authorize=lambda actor, action, workspace: (
                actor is self.actor and workspace == self.workspace
                and action == "integrations:read" or
                actor is self.actor and workspace == self.workspace
                and action == "integrations:manage"
            ),
            clock=lambda: self.now[0],
        )
        self.ledger.configure(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account", next_run_at=1000,
        )

    def test_health_is_aggregate_and_workspace_scoped(self):
        cycle = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.ledger.finish(
            actor=self.actor, workspace_id=self.workspace, cycle_id=cycle,
            outcome_category="none", next_run_at=2000,
        )
        health = WorkspaceOAuthRefreshObservability(
            refresh_ledger=self.ledger,
        ).workspace_health(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(health.scheduled, 1)
        self.assertEqual(health.due, 0)
        self.assertEqual(health.active_cycles, 0)
        self.assertEqual(health.completed_24h, 1)
        self.assertFalse(hasattr(health, "account_id"))

    def test_unauthorized_health_read_is_denied(self):
        with self.assertRaises(PermissionError):
            WorkspaceOAuthRefreshObservability(
                refresh_ledger=self.ledger,
            ).workspace_health(actor=object(), workspace_id=self.workspace)


if __name__ == "__main__":
    unittest.main()
