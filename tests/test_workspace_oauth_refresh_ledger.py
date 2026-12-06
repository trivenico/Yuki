import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.workspace_oauth_refresh_ledger import (
    WorkspaceOAuthRefreshAlreadyActive,
    WorkspaceOAuthRefreshLedger,
    WorkspaceOAuthRefreshLedgerError,
)


class WorkspaceOAuthRefreshLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [1000]
        self.actor = SimpleNamespace(user_id="owner")
        self.workspace = "ws-" + "a" * 24
        self.ledger = WorkspaceOAuthRefreshLedger(
            str(Path(self.temp.name) / "refresh.db"),
            authorize=lambda actor, action, workspace: (
                actor is self.actor and workspace == self.workspace
                and action in {"integrations:manage", "integrations:read", "workspace:audit:read"}
            ),
            clock=lambda: self.now[0],
            reauthorization_check=lambda actor, workspace, provider, account: actor is self.actor,
        )
        self.ledger.configure(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account", next_run_at=1000,
        )

    def test_schedule_due_and_multiple_completed_cycles(self):
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), (("provider", "account", 1000),))
        first = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.ledger.finish(
            actor=self.actor, workspace_id=self.workspace, cycle_id=first,
            outcome_category="none", next_run_at=1100,
        )
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())
        self.now[0] = 1100
        second = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.assertNotEqual(first, second)

    def test_only_one_active_cycle_and_heartbeat_fencing(self):
        cycle = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        with self.assertRaises(WorkspaceOAuthRefreshAlreadyActive):
            self.ledger.start(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )
        self.now[0] += 10
        self.assertTrue(self.ledger.heartbeat(
            actor=self.actor, workspace_id=self.workspace, cycle_id=cycle,
        ))
        self.assertTrue(self.ledger.heartbeat(
            actor=self.actor, workspace_id=self.workspace, cycle_id="0" * 32,
        ) is False)

    def test_uncertain_outcome_is_never_scheduled_for_automatic_retry(self):
        cycle = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.ledger.finish(
            actor=self.actor, workspace_id=self.workspace, cycle_id=cycle,
            outcome_category="uncertain", next_run_at=1001,
        )
        self.now[0] = 100000
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())

    def test_stale_cycle_keeps_lock_until_explicit_resolution(self):
        cycle = self.ledger.start(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
        )
        self.now[0] += 100
        self.assertEqual(self.ledger.mark_stale(
            actor=self.actor, workspace_id=self.workspace, older_than_seconds=30,
        ), 1)
        with self.assertRaises(WorkspaceOAuthRefreshAlreadyActive):
            self.ledger.start(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
            )
        with self.assertRaises(WorkspaceOAuthRefreshLedgerError):
            self.ledger.finish(
                actor=self.actor, workspace_id=self.workspace, cycle_id=cycle,
                outcome_category="none", next_run_at=1100,
            )
        self.ledger.resolve_stale(
            actor=self.actor, workspace_id=self.workspace,
            cycle_id=cycle, next_run_at=self.now[0] + 1,
        )
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())
        with self.assertRaises(WorkspaceOAuthRefreshLedgerError):
            self.ledger.reschedule_after_reauthorization(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account",
                expected_updated_at=self.now[0], next_run_at=self.now[0],
            )
        self.now[0] += 1
        self.ledger.reschedule_after_reauthorization(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account",
            expected_updated_at=self.now[0] - 1, next_run_at=self.now[0],
        )
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), (("provider", "account", self.now[0]),))

    def test_authorization_and_input_validation(self):
        denied = WorkspaceOAuthRefreshLedger(
            str(Path(self.temp.name) / "denied.db"),
            authorize=lambda *_: False, clock=lambda: self.now[0],
        )
        with self.assertRaises(PermissionError):
            denied.due(actor=self.actor, workspace_id=self.workspace)
        with self.assertRaises(ValueError):
            self.ledger.configure(
                actor=self.actor, workspace_id=self.workspace,
                provider_id="provider", account_id="account", next_run_at=True,
            )


if __name__ == "__main__":
    unittest.main()
