import tempfile
import unittest
from pathlib import Path

from automation.adaptive_delegation import AdaptiveDelegationPlanner
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class AdaptiveDelegationPlannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        db = str(Path(self.temp.name) / "yuki.sqlite3")
        store = WorkflowRunStore(db)
        runtime = TaskRuntime(
            store,
            authorize=lambda actor, action, task: actor == "alice" and action in {
                "task:create", "task:read", "task:cancel"
            },
        )
        authorize = lambda actor, action, resource: actor == "alice" and action in {
            "agent:plan", "agent:dispatch", "agent:read"
        }
        agents = [
            SpecialistAgent("research", "Research", frozenset({"research"}), "emit",
                            frozenset({"web:read"})),
            SpecialistAgent("writer", "Writer", frozenset({"write"}), "emit"),
        ]
        self.coordinator = SpecialistAgentCoordinator(
            runtime, db, agents, authorize=authorize,
        )

    def test_model_permissions_are_discarded_and_approval_is_forced(self):
        planner = AdaptiveDelegationPlanner(
            self.coordinator,
            build_plan=lambda goal: [
                SubtaskSpec(
                    "research", goal, ("research",),
                    requires_approval=False,
                    required_permissions=("web:read",),
                ),
                SubtaskSpec(
                    "write", "Write using verified findings", ("write",),
                    depends_on=("research",),
                    requires_approval=False,
                    required_permissions=("admin:write",),
                ),
            ],
        )
        plan = planner.plan_and_dispatch(
            actor_id="alice", goal="Research and write a report",
            idempotency_key="adaptive-plan-1",
        )
        by_id = {item.subtask_id: item for item in plan.subtasks}
        self.assertTrue(by_id["research"].requires_approval)
        self.assertEqual(by_id["research"].required_permissions, ())
        self.assertTrue(by_id["write"].requires_approval)
        self.assertEqual(by_id["write"].required_permissions, ())
        self.assertIsNotNone(by_id["research"].task_id)
        self.assertIsNone(by_id["write"].task_id)

    def test_unknown_capability_and_malformed_plan_fail_closed(self):
        planner = AdaptiveDelegationPlanner(
            self.coordinator,
            build_plan=lambda goal: [SubtaskSpec("task", goal, ("root",))],
        )
        with self.assertRaises(ValueError):
            planner.plan_and_dispatch(
                actor_id="alice", goal="Do work", idempotency_key="unknown-capability",
            )
        malformed = AdaptiveDelegationPlanner(
            self.coordinator, build_plan=lambda goal: "not a typed plan",
        )
        with self.assertRaises(ValueError):
            malformed.plan_and_dispatch(
                actor_id="alice", goal="Do work", idempotency_key="malformed",
            )

    def test_empty_and_unbounded_goals_are_rejected(self):
        planner = AdaptiveDelegationPlanner(
            self.coordinator,
            build_plan=lambda goal: [SubtaskSpec("task", goal, ("research",))],
            max_goal_chars=20,
        )
        for goal in (" ", "x" * 21, "bad\x00goal"):
            with self.subTest(goal=goal), self.assertRaises(ValueError):
                planner.plan_and_dispatch(
                    actor_id="alice", goal=goal, idempotency_key="invalid-goal",
                )


if __name__ == "__main__":
    unittest.main()
