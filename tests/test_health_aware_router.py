import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import (
    AgentPlanError, SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec,
)
from automation.agent_health import AgentHealthStore
from automation.provider_health import ProviderHealthStore
from automation.health_aware_router import HealthAwareAgentRouter
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class HealthAwareAgentRouterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        store = WorkflowRunStore(str(root / "workflow.sqlite3"))
        self.runtime = TaskRuntime(store, authorize=lambda *_: True)
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, str(root / "agents.sqlite3"),
            (
                SpecialistAgent("research", "Research", frozenset({"research"}), "emit", frozenset({"web:read"})),
                SpecialistAgent("research2", "Research 2", frozenset({"research"}), "emit", frozenset({"web:read"})),
                SpecialistAgent("disabled", "Disabled", frozenset({"research"}), "emit", frozenset({"web:read"}), False),
                SpecialistAgent("unauthorized", "Unauthorized", frozenset({"research"}), "emit"),
            ),
            authorize=lambda *_: True,
        )
        self.agent_health = AgentHealthStore(str(root / "agent-health.sqlite3"))
        self.provider_health = ProviderHealthStore(str(root / "provider-health.sqlite3"))
        self.router = HealthAwareAgentRouter(
            self.coordinator, self.agent_health, self.provider_health,
            provider_by_agent={"research": "provider-a", "research2": "provider-b",
                               "disabled": "provider-a", "unauthorized": "provider-a"},
        )
        self.subtask = SubtaskSpec(
            "collect", "Collect sources", ("research",), required_permissions=("web:read",)
        )

    def _healthy(self, agent, provider):
        self.agent_health.heartbeat(worker_id="worker-" + agent, agent_ids=(agent,), status="running")
        self.provider_health.record_probe(provider_id=provider, available=True)

    def test_fails_closed_without_worker_and_provider_health(self):
        with self.assertRaises(AgentPlanError):
            self.router.select(self.subtask)

    def test_filters_disabled_permission_mismatch_and_unhealthy_agents(self):
        self._healthy("disabled", "provider-a")
        self._healthy("unauthorized", "provider-a")
        with self.assertRaises(AgentPlanError):
            self.router.select(self.subtask)

    def test_selects_only_candidate_with_fresh_worker_and_provider(self):
        self._healthy("research", "provider-a")
        decision = self.router.select(self.subtask)
        self.assertEqual(decision.agent_id, "research")
        self.assertEqual(decision.provider_id, "provider-a")
        self.assertEqual(decision.worker_count, 1)

    def test_deterministic_metrics_tiebreak_and_capability_fit(self):
        self._healthy("research", "provider-a")
        self._healthy("research2", "provider-b")
        # Equal capability fit; observed performance determines winner.
        self.provider_health.record_outcome(
            provider_id="provider-a", agent_id="research",
            succeeded=False, latency_ms=900, error_code="provider_timeout",
        )
        self.provider_health.record_outcome(
            provider_id="provider-b", agent_id="research2",
            succeeded=True, latency_ms=100,
        )
        decision = self.router.select(self.subtask)
        self.assertEqual(decision.agent_id, "research2")

    def test_open_circuit_excludes_candidate_even_with_live_worker(self):
        self._healthy("research", "provider-a")
        self.provider_health.record_probe(provider_id="provider-a", available=False)
        with self.assertRaises(AgentPlanError):
            self.router.select(self.subtask)

    def test_stale_worker_is_not_eligible(self):
        self.provider_health.record_probe(provider_id="provider-a", available=True)
        with self.assertRaises(AgentPlanError):
            self.router.select(self.subtask)

    def test_planning_is_available_offline_and_dispatch_uses_health_router(self):
        self._healthy("research2", "provider-b")
        self.coordinator.set_health_router(self.router)
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="health-routed-plan",
            subtasks=[self.subtask],
        )
        # Planning remains deterministic and durable without requiring a live worker.
        self.assertEqual(plan.subtasks[0].agent_id, "research")
        advanced = self.coordinator.advance(
            actor_id="alice", plan_id=plan.plan_id,
        )
        self.assertEqual(advanced.subtasks[0].agent_id, "research2")
        self.assertIsNotNone(advanced.subtasks[0].task_id)

    def test_dispatch_fails_closed_when_provider_has_no_fresh_probe(self):
        self.coordinator.set_health_router(self.router)
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="health-routed-no-candidate",
            subtasks=[self.subtask],
        )
        with self.assertRaises(AgentPlanError):
            self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        current = self.coordinator.get_plan(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(current.subtasks[0].status, "pending")
        self.assertIsNone(current.subtasks[0].task_id)

    def test_health_routing_can_queue_without_worker_heartbeat(self):
        self.provider_health.record_probe(provider_id="provider-a", available=True)
        decision = self.router.select(self.subtask, require_worker_health=False)
        self.assertEqual(decision.agent_id, "research")
        self.assertEqual(decision.worker_count, 0)
        self.assertIn(
            "worker_liveness_not_required_for_durable_queueing",
            decision.rationale,
        )

    def test_advance_reselects_before_creating_any_runtime_task(self):
        self._healthy("research", "provider-a")
        self._healthy("research2", "provider-b")
        self.coordinator.set_health_router(self.router)
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="health-reroute-before-dispatch",
            subtasks=[self.subtask],
        )
        self.assertEqual(plan.subtasks[0].agent_id, "research")
        self.provider_health.record_probe(provider_id="provider-a", available=False)

        advanced = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(advanced.subtasks[0].agent_id, "research2")
        self.assertIsNotNone(advanced.subtasks[0].task_id)

    def test_advance_keeps_task_pending_when_all_health_candidates_disappear(self):
        self._healthy("research", "provider-a")
        self.coordinator.set_health_router(self.router)
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="health-pending-before-dispatch",
            subtasks=[self.subtask],
        )
        self.provider_health.record_probe(provider_id="provider-a", available=False)

        with self.assertRaises(AgentPlanError):
            self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        current = self.coordinator.get_plan(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(current.subtasks[0].status, "pending")
        self.assertIsNone(current.subtasks[0].task_id)


if __name__ == "__main__":
    unittest.main()
