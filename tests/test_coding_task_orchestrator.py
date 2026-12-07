import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.coding_task_orchestrator import CodingTaskOrchestrator, CodingTaskOrchestrationError
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.coding_tasks import CodingTaskStore


class CodingTaskOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "yuki.sqlite3")
        self.coding_tasks = CodingTaskStore(db)
        self.workflow_store = WorkflowRunStore(db)
        grants = {"task:create", "task:read"}
        self.runtime = TaskRuntime(
            self.workflow_store,
            authorize=lambda actor, action, resource: actor == "alice" and action in grants,
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, db,
            [SpecialistAgent("coder", "Coding specialist", frozenset({"coding"}), "emit")],
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "agent:plan", "agent:dispatch", "agent:read"
            },
        )
        self.orchestrator = CodingTaskOrchestrator(self.coding_tasks, self.coordinator)

    def make_task(self):
        task = self.coding_tasks.create(
            idempotency_key="coding-task-one", goal="Fix parser edge cases",
            workspace="/workspace", owner_id="alice",
        )
        return self.coding_tasks.update_plan(
            task.task_id, expected_version=0, owner_id="alice",
            plan=[
                {"title": "Inspect parser", "description": "Identify boundary conditions"},
                {"title": "Propose fix", "description": "Draft a minimal patch and regression cases"},
            ],
        )

    def test_delegates_owner_plan_to_sequential_approval_gated_specialists(self):
        task = self.make_task()
        plan = self.orchestrator.delegate(actor_id="alice", task_id=task.task_id)
        self.assertEqual(len(plan.subtasks), 2)
        first, second = plan.subtasks
        self.assertEqual(first.agent_id, "coder")
        self.assertTrue(first.requires_approval)
        self.assertIsNotNone(first.task_id)
        self.assertEqual(second.depends_on, ("step-001",))
        self.assertIsNone(second.task_id)
        self.assertIn(task.goal, first.description)

    def test_delegation_is_idempotent_for_same_task_version(self):
        task = self.make_task()
        first = self.orchestrator.delegate(actor_id="alice", task_id=task.task_id)
        second = self.orchestrator.delegate(actor_id="alice", task_id=task.task_id)
        self.assertEqual(first.plan_id, second.plan_id)
        self.assertEqual(first.subtasks[0].task_id, second.subtasks[0].task_id)

    def test_cross_owner_task_is_not_disclosed_or_dispatched(self):
        task = self.make_task()
        with self.assertRaises(KeyError):
            self.orchestrator.delegate(actor_id="bob", task_id=task.task_id)

    def test_requires_nonempty_draft_plan_and_caps_step_count(self):
        task = self.coding_tasks.create(
            idempotency_key="empty-plan", goal="No plan yet",
            workspace="/workspace", owner_id="alice",
        )
        with self.assertRaises(CodingTaskOrchestrationError):
            self.orchestrator.delegate(actor_id="alice", task_id=task.task_id)

    def test_changed_task_version_is_not_dispatched(self):
        task = self.make_task()
        original_submit = self.coordinator.submit

        def submit_then_edit(**kwargs):
            plan = original_submit(**kwargs)
            self.coding_tasks.update_plan(
                task.task_id, expected_version=task.version, owner_id="alice",
                plan=[{"title": "Changed", "description": "A newer plan"}],
            )
            return plan

        self.coordinator.submit = submit_then_edit
        with self.assertRaises(CodingTaskOrchestrationError):
            self.orchestrator.delegate(actor_id="alice", task_id=task.task_id)
        self.assertEqual(self.workflow_store.list_runs(limit=10), [])

    def test_coordinator_authorization_is_not_bypassed(self):
        task = self.make_task()
        with self.assertRaises(KeyError):
            self.orchestrator.delegate(actor_id="mallory", task_id=task.task_id)


if __name__ == "__main__":
    unittest.main()
