import unittest
from types import SimpleNamespace

from automation.workspace_oauth_refresh_supervisor import (
    WorkspaceOAuthRefreshBinding, WorkspaceOAuthRefreshSupervisor,
)


class RefreshService:
    def __init__(self, status="refreshed", fail=False):
        self.status = status
        self.fail = fail
        self.calls = []
    def refresh(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("secret-bearing provider failure")
        return SimpleNamespace(status=self.status)


class WorkspaceOAuthRefreshSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.actor = SimpleNamespace(user_id="owner")
        self.workspace = "ws-" + "x" * 24

    def test_runs_bounded_sequential_workspace_batch(self):
        a, b = RefreshService("refreshed"), RefreshService("not_due")
        bindings = [
            WorkspaceOAuthRefreshBinding("provider-a", "account-1", a),
            WorkspaceOAuthRefreshBinding("provider-b", "account-2", b),
        ]
        supervisor = WorkspaceOAuthRefreshSupervisor(
            resolve_bindings=lambda actor, workspace: bindings,
            authorize=lambda actor, workspace: actor is self.actor and workspace == self.workspace,
        )
        report = supervisor.run_cycle(
            actor=self.actor, workspace_id=self.workspace, max_accounts=2,
        )
        self.assertEqual((report.attempted, report.refreshed, report.not_due, report.failed),
                         (2, 1, 1, 0))
        self.assertEqual(a.calls[0]["workspace_id"], self.workspace)

    def test_denies_unauthorized_actor_before_resolving_bindings(self):
        calls = []
        supervisor = WorkspaceOAuthRefreshSupervisor(
            resolve_bindings=lambda *_: calls.append("resolve") or [],
            authorize=lambda *_: False,
        )
        with self.assertRaises(PermissionError):
            supervisor.run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual(calls, [])

    def test_bounds_binding_materialization_and_rejects_duplicates(self):
        def infinite(*_):
            index = 0
            while True:
                index += 1
                yield WorkspaceOAuthRefreshBinding("provider", str(index), RefreshService())
        supervisor = WorkspaceOAuthRefreshSupervisor(
            resolve_bindings=infinite, authorize=lambda *_: True,
        )
        with self.assertRaisesRegex(ValueError, "exceeds cycle limit"):
            supervisor.run_cycle(
                actor=self.actor, workspace_id=self.workspace, max_accounts=2,
            )
        service = RefreshService()
        duplicate = WorkspaceOAuthRefreshBinding("provider", "same", service)
        supervisor = WorkspaceOAuthRefreshSupervisor(
            resolve_bindings=lambda *_: [duplicate, duplicate],
            authorize=lambda *_: True,
        )
        with self.assertRaisesRegex(ValueError, "duplicate"):
            supervisor.run_cycle(actor=self.actor, workspace_id=self.workspace)

    def test_provider_limit_and_cooperative_stop(self):
        services = [RefreshService() for _ in range(3)]
        bindings = [
            WorkspaceOAuthRefreshBinding("same-provider", str(i), service)
            for i, service in enumerate(services)
        ]
        supervisor = WorkspaceOAuthRefreshSupervisor(
            resolve_bindings=lambda *_: bindings, authorize=lambda *_: True,
            max_per_provider=2,
        )
        report = supervisor.run_cycle(
            actor=self.actor, workspace_id=self.workspace, max_accounts=3,
        )
        self.assertEqual((report.attempted, report.failed), (2, 1))
        stops = iter([False, True])
        report = supervisor.run_cycle(
            actor=self.actor, workspace_id=self.workspace, max_accounts=3,
            should_stop=lambda: next(stops),
        )
        self.assertEqual((report.attempted, report.interrupted), (1, True))

    def test_provider_errors_are_sanitized(self):
        service = RefreshService(fail=True)
        supervisor = WorkspaceOAuthRefreshSupervisor(
            resolve_bindings=lambda *_: [
                WorkspaceOAuthRefreshBinding("provider", "account", service)
            ],
            authorize=lambda *_: True,
        )
        report = supervisor.run_cycle(actor=self.actor, workspace_id=self.workspace)
        self.assertEqual((report.attempted, report.failed), (1, 1))


if __name__ == "__main__":
    unittest.main()
