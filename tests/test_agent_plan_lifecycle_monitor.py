import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.agent_evaluation_evidence import AgentEvaluationEvidenceStore
from automation.agent_plan_evaluator import AgentPlanEvaluator, VerificationDecision
from automation.agent_plan_lifecycle_monitor import AgentPlanLifecycleMonitor
from automation.agent_plan_monitor_subscriptions import AgentPlanMonitorSubscriptionStore
from automation.agent_plan_monitor_supervisor import AgentPlanMonitorSupervisor
from automation.bounded_agent_replanner import BoundedAgentReplanner
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class AgentPlanLifecycleMonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.workflow_store = WorkflowRunStore(str(root / "runtime.sqlite3"))
        self.runtime = TaskRuntime(
            self.workflow_store,
            authorize=lambda actor, action, resource: actor == "owner" and action in {
                "task:create", "task:read", "task:cancel"
            },
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, str(root / "plans.sqlite3"),
            [SpecialistAgent("researcher", "Researcher", frozenset({"research"}), "emit")],
            authorize=lambda actor, action, resource: actor == "owner" and action in {
                "agent:plan", "agent:dispatch", "agent:read"
            },
        )
        self.evidence = AgentEvaluationEvidenceStore(
            root / "evidence.sqlite3",
            authorize=lambda owner, action, plan: owner == "owner" and action in {
                "agent:evidence:write", "agent:evidence:read"
            },
        )
        self.plan = self.coordinator.submit(
            actor_id="owner", idempotency_key="monitor-source",
            subtasks=[SubtaskSpec("research", "Research topic", ("research",), requires_approval=False)],
        )
        dispatched = self.coordinator.advance(actor_id="owner", plan_id=self.plan.plan_id)
        self.task_id = dispatched.subtasks[0].task_id
        claimed = self.workflow_store.claim_next(worker_id="test-worker")
        self.workflow_store.transition(
            self.task_id, expected_version=claimed.version, to_state="succeeded",
            result={"output": "Needs more evidence"},
        )
        completed = self.workflow_store.get(self.task_id)
        self.workflow_store.append_task_event(
            self.task_id, kind="task.completed", actor_id="owner",
            payload={"state_version": completed.version},
            expected_version=completed.version,
        )
        evaluator = AgentPlanEvaluator(
            self.coordinator,
            verifier_by_capability={"research": ("reviewer", lambda *_: VerificationDecision(
                False, "reviewer", "Evidence threshold not met."
            ))},
            evidence_store=self.evidence,
        )
        self.replanner = BoundedAgentReplanner(
            self.coordinator, evaluator, self.evidence,
            build_followup=lambda *_: [
                SubtaskSpec("remediate", "Collect additional evidence", ("research",))
            ],
        )

    def _monitor(self):
        return AgentPlanLifecycleMonitor(
            self.coordinator, self.replanner,
            Path(self.temp.name) / "monitor.sqlite3",
            authorize=lambda owner, action, plan: owner == "owner"
                and action == "agent:lifecycle:monitor",
        )

    def test_terminal_event_replans_once_and_checkpoint_survives_restart(self):
        monitor = self._monitor()
        first = monitor.poll(owner_id="owner", plan_id=self.plan.plan_id)
        self.assertEqual(first.terminal_events, 1)
        self.assertIsNotNone(first.replan.followup_plan)
        self.assertEqual(first.next_round, 2)

        restarted = self._monitor()
        second = restarted.poll(owner_id="owner", plan_id=self.plan.plan_id)
        self.assertEqual(second.events_read, 0)
        self.assertEqual(second.terminal_events, 0)
        self.assertIsNone(second.replan)
        self.assertEqual(second.next_round, 2)

    def test_concurrent_pollers_reconcile_terminal_event_once(self):
        first_monitor = self._monitor()
        second_monitor = self._monitor()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(first_monitor.poll, owner_id="owner", plan_id=self.plan.plan_id),
                pool.submit(second_monitor.poll, owner_id="owner", plan_id=self.plan.plan_id),
            ]
            results = [future.result(timeout=10) for future in futures]

        self.assertEqual(sum(result.terminal_events for result in results), 1)
        self.assertEqual(
            sum(
                result.replan is not None and result.replan.followup_plan is not None
                for result in results
            ),
            1,
        )
        self.assertEqual(max(result.next_round for result in results), 2)

    def test_owner_subscription_to_verified_replan_stays_approval_gated(self):
        subscriptions = AgentPlanMonitorSubscriptionStore(
            Path(self.temp.name) / "subscriptions.sqlite3",
            authorize_owner=lambda owner, action, plan: owner == "owner" and action in {
                "agent:lifecycle:subscribe", "agent:lifecycle:unsubscribe"
            },
            authorize_service=lambda actor, action: actor == "monitor-service"
                and action == "agent:lifecycle:subscriptions:read",
        )
        subscriptions.subscribe(owner_id="owner", plan_id=self.plan.plan_id)

        class CapturingMonitor:
            def __init__(self, delegate):
                self.delegate = delegate
                self.results = []

            def poll(self, *, owner_id, plan_id):
                result = self.delegate.poll(owner_id=owner_id, plan_id=plan_id)
                self.results.append(result)
                return result

        captured = CapturingMonitor(self._monitor())
        supervisor = AgentPlanMonitorSupervisor(
            captured,
            lambda: subscriptions.list_for_monitor(
                service_actor_id="monitor-service", limit=10,
            ),
        )
        cycle = supervisor.run_cycle()
        self.assertEqual(cycle.plans_seen, 1)
        self.assertEqual(cycle.plans_polled, 1)
        self.assertEqual(len(captured.results), 1)
        followup = captured.results[0].replan.followup_plan
        self.assertIsNotNone(followup)
        self.assertEqual(len(followup.subtasks), 1)
        self.assertTrue(followup.subtasks[0].requires_approval)
        self.assertEqual(followup.subtasks[0].status, "pending")
        self.assertIsNone(followup.subtasks[0].task_id)

        subscriptions.unsubscribe(owner_id="owner", plan_id=self.plan.plan_id)
        empty_cycle = supervisor.run_cycle()
        self.assertEqual(empty_cycle.plans_seen, 0)
        self.assertEqual(empty_cycle.plans_polled, 0)
        self.assertEqual(len(captured.results), 1)

    def test_monitor_fails_closed_without_checkpoint_authorization(self):
        monitor = AgentPlanLifecycleMonitor(
            self.coordinator, self.replanner,
            Path(self.temp.name) / "denied.sqlite3",
            authorize=lambda *_: False,
        )
        with self.assertRaises(PermissionError):
            monitor.poll(owner_id="owner", plan_id=self.plan.plan_id)


if __name__ == "__main__":
    unittest.main()
