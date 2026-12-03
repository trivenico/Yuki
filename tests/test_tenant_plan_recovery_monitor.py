import unittest
from dataclasses import dataclass

from automation.task_ownership import TaskOwnerContext
from automation.tenant_plan_recovery_monitor import TenantPlanRecoveryMonitor


@dataclass(frozen=True)
class FakePlan:
    plan_id: str
    tenant_id: str
    owner_principal_id: str


class FakeCoordinator:
    def __init__(self, owner, plan):
        self.owner = owner
        self.plan = plan
        self.calls = []

    def recover_plan(self, *, plan_id):
        self.calls.append(plan_id)
        return self.plan


class TenantPlanRecoveryMonitorTests(unittest.TestCase):
    def setUp(self):
        self.owner = TaskOwnerContext("tenant-a", "principal-a")
        self.plan = FakePlan("plan-1", "tenant-a", "principal-a")
        self.coordinator = FakeCoordinator(self.owner, self.plan)
        self.monitor = TenantPlanRecoveryMonitor(
            resolve_owner=lambda principal, plan: self.owner,
            coordinator_factory=lambda owner: self.coordinator,
        )

    def test_resolves_trusted_tenant_context_and_recovers_exact_plan(self):
        result = self.monitor.poll(owner_id="principal-a", plan_id="plan-1")
        self.assertEqual(result, self.plan)
        self.assertEqual(self.coordinator.calls, ["plan-1"])

    def test_rejects_owner_resolver_that_returns_untrusted_mapping(self):
        monitor = TenantPlanRecoveryMonitor(
            resolve_owner=lambda *_: {
                "tenant_id": "tenant-a", "owner_principal_id": "principal-a"
            },
            coordinator_factory=lambda _: self.coordinator,
        )
        with self.assertRaises(TypeError):
            monitor.poll(owner_id="principal-a", plan_id="plan-1")
        self.assertEqual(self.coordinator.calls, [])

    def test_rejects_subscription_principal_mismatch(self):
        with self.assertRaises(PermissionError):
            self.monitor.poll(owner_id="principal-b", plan_id="plan-1")
        self.assertEqual(self.coordinator.calls, [])

    def test_rejects_coordinator_bound_to_different_owner(self):
        other = TaskOwnerContext("tenant-b", "principal-a")
        coordinator = FakeCoordinator(other, FakePlan("plan-1", "tenant-b", "principal-a"))
        monitor = TenantPlanRecoveryMonitor(
            resolve_owner=lambda *_: self.owner,
            coordinator_factory=lambda _: coordinator,
        )
        with self.assertRaises(PermissionError):
            monitor.poll(owner_id="principal-a", plan_id="plan-1")
        self.assertEqual(coordinator.calls, [])

    def test_rejects_recovery_result_outside_exact_tenant_plan(self):
        self.coordinator.plan = FakePlan("plan-1", "tenant-b", "principal-a")
        with self.assertRaises(PermissionError):
            self.monitor.poll(owner_id="principal-a", plan_id="plan-1")

    def test_requires_recovery_capability(self):
        class NotARecoveryCoordinator:
            owner = self.owner

        monitor = TenantPlanRecoveryMonitor(
            resolve_owner=lambda *_: self.owner,
            coordinator_factory=lambda _: NotARecoveryCoordinator(),
        )
        with self.assertRaises(TypeError):
            monitor.poll(owner_id="principal-a", plan_id="plan-1")


    def test_existing_supervisor_runs_only_owner_consented_tenant_recovery(self):
        import tempfile
        from pathlib import Path

        from automation.agent_plan_monitor_subscriptions import AgentPlanMonitorSubscriptionStore
        from automation.agent_plan_monitor_supervisor import AgentPlanMonitorSupervisor

        with tempfile.TemporaryDirectory() as temp:
            subscriptions = AgentPlanMonitorSubscriptionStore(
                Path(temp) / "subscriptions.sqlite3",
                authorize_owner=lambda owner, action, plan: (
                    owner == "principal-a" and action == "agent:lifecycle:subscribe"
                ),
                authorize_service=lambda actor, action: (
                    actor == "recovery-service"
                    and action == "agent:lifecycle:subscriptions:read"
                ),
            )
            subscriptions.subscribe(owner_id="principal-a", plan_id="plan-1")
            supervisor = AgentPlanMonitorSupervisor(
                self.monitor,
                lambda: subscriptions.list_for_monitor(
                    service_actor_id="recovery-service", limit=10
                ),
                max_plans_per_cycle=10,
            )
            cycle = supervisor.run_cycle()
            self.assertEqual(cycle.plans_seen, 1)
            self.assertEqual(cycle.plans_polled, 1)
            self.assertEqual(self.coordinator.calls, ["plan-1"])
            subscriptions.unsubscribe(owner_id="principal-a", plan_id="plan-1")
            empty = supervisor.run_cycle()
            self.assertEqual(empty.plans_seen, 0)
            self.assertEqual(empty.plans_polled, 0)
            self.assertEqual(self.coordinator.calls, ["plan-1"])



if __name__ == "__main__":
    unittest.main()
