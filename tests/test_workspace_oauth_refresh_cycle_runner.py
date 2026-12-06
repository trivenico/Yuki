import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.workspace_oauth_refresh_cycle_runner import WorkspaceOAuthRefreshCycleRunner
from automation.provider_rate_limit_ledger import ProviderRateLimitLedger
from automation.workspace_oauth_refresh_ledger import WorkspaceOAuthRefreshLedger
from automation.workspace_oauth_refresh_supervisor import WorkspaceOAuthRefreshBinding
from core.workspace_oauth_refresh import WorkspaceOAuthRefreshError


class FakeRefreshService:
    def __init__(self, result=None, error=None):
        self.result = result or SimpleNamespace(status="refreshed")
        self.error = error
        self.calls = 0

    def refresh(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.result


class WorkspaceOAuthRefreshCycleRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [1000]
        self.actor = SimpleNamespace(user_id="owner")
        self.workspace = "ws-" + "b" * 24
        self.ledger = WorkspaceOAuthRefreshLedger(
            str(Path(self.temp.name) / "ledger.db"),
            authorize=lambda actor, action, workspace: (
                actor is self.actor and workspace == self.workspace
            ),
            clock=lambda: self.now[0],
        )
        self.ledger.configure(
            actor=self.actor, workspace_id=self.workspace,
            provider_id="provider", account_id="account", next_run_at=1000,
        )

    def runner(self, service, *, binding_ids=("provider", "account"), next_run=None):
        binding = WorkspaceOAuthRefreshBinding(
            binding_ids[0], binding_ids[1], service,
        )
        return WorkspaceOAuthRefreshCycleRunner(
            ledger=self.ledger,
            resolve_binding=lambda *_: binding,
            authorize=lambda actor, workspace: actor is self.actor and workspace == self.workspace,
            next_run_at=next_run or (lambda outcome, now: now + 60),
            clock=lambda: self.now[0],
        )

    def test_success_is_recorded_and_schedule_moves_forward(self):
        service = FakeRefreshService()
        report = self.runner(service).run_cycle(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual((report.due, report.attempted, report.refreshed), (1, 1, 1))
        self.assertEqual(service.calls, 1)
        self.now[0] += 59
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())
        self.now[0] += 1
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), (("provider", "account", 1060),))

    def test_known_pre_exchange_failure_is_rescheduled(self):
        service = FakeRefreshService(error=WorkspaceOAuthRefreshError("refresh_not_started"))
        report = self.runner(service).run_cycle(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual(report.retry_scheduled, 1)
        self.assertEqual(report.reauthorization_required, 0)
        self.now[0] += 59
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())
        self.now[0] += 1
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), (("provider", "account", 1060),))

    def test_uncertain_exchange_is_never_automatically_retried(self):
        service = FakeRefreshService(
            error=WorkspaceOAuthRefreshError("refresh_outcome_uncertain_reauthorization_required"),
        )
        report = self.runner(service).run_cycle(
            actor=self.actor, workspace_id=self.workspace,
        )
        self.assertEqual(report.reauthorization_required, 1)
        self.now[0] = 10**8
        self.assertEqual(self.ledger.due(
            actor=self.actor, workspace_id=self.workspace,
        ), ())

    def test_binding_mismatch_fails_closed_without_refresh(self):
        service = FakeRefreshService()
        report = self.runner(
            service, binding_ids=("other-provider", "account"),
        ).run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(report.reauthorization_required, 1)
        self.assertEqual(service.calls, 0)

    def test_cooperative_stop_does_not_reserve_a_cycle(self):
        service = FakeRefreshService()
        report = self.runner(service).run_cycle(
            actor=self.actor, workspace_id=self.workspace,
            should_stop=lambda: True,
        )
        self.assertTrue(report.interrupted)
        self.assertEqual(report.attempted, 0)
        self.assertEqual(service.calls, 0)

    def test_provider_quota_denial_skips_exchange_and_reschedules(self):
        service = FakeRefreshService()
        limiter = ProviderRateLimitLedger(
            self.ledger.database_path,
            policies={"provider": (1, 0.1)},
            clock=lambda: self.now[0],
        )
        self.assertTrue(limiter.acquire("provider").allowed)
        runner = WorkspaceOAuthRefreshCycleRunner(
            ledger=self.ledger,
            resolve_binding=lambda *_: WorkspaceOAuthRefreshBinding("provider", "account", service),
            authorize=lambda actor, workspace: actor is self.actor and workspace == self.workspace,
            next_run_at=lambda outcome, now: now + 30,
            clock=lambda: self.now[0],
            provider_rate_limiter=limiter,
        )
        report = runner.run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(report.retry_scheduled, 1)
        self.assertEqual(service.calls, 0)

    def test_authorization_denial_precedes_due_item_access(self):
        runner = WorkspaceOAuthRefreshCycleRunner(
            ledger=self.ledger, resolve_binding=lambda *_: None,
            authorize=lambda *_: False,
            next_run_at=lambda outcome, now: now + 60,
            clock=lambda: self.now[0],
        )
        with self.assertRaises(PermissionError):
            runner.run_cycle(actor=self.actor, workspace_id=self.workspace)


if __name__ == "__main__":
    unittest.main()
