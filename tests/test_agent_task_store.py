import tempfile
import unittest
from pathlib import Path

from core.agent_task_store import AgentTaskStore
from core.agent_orchestration import Agent, AgentOrchestrator, AgentRegistry
from core.permissions import PermissionGate
from core.planner import PlanTask


class AgentTaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = AgentTaskStore(Path(self.temp_dir.name) / "tasks.sqlite3")
        self.tasks = (PlanTask("research", "Research", ("research",)),)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_execution_id_is_idempotent_and_completed_result_is_durable(self):
        self.assertTrue(self.store.create_execution("run-1", self.tasks))
        self.assertFalse(self.store.create_execution("run-1", self.tasks))
        self.assertTrue(self.store.transition("run-1", "research", "running", agent="researcher"))
        self.assertTrue(self.store.transition(
            "run-1", "research", "completed", result={"evidence": ["checked"]}
        ))
        record = self.store.get_execution("run-1")[0]
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["result"], {"evidence": ["checked"]})

    def test_execution_id_cannot_be_reused_for_a_different_task_set(self):
        self.store.create_execution("run-bound", self.tasks)
        different = (PlanTask("other", "Other task", ("research",)),)
        with self.assertRaisesRegex(ValueError, "different task set"):
            self.store.create_execution("run-bound", different)

    def test_invalid_transition_and_unknown_task_are_rejected(self):
        self.store.create_execution("run-2", self.tasks)
        self.assertFalse(self.store.transition("run-2", "research", "completed", result={}))
        self.assertFalse(self.store.transition("run-2", "missing", "running"))

    def test_restart_recovery_fails_running_without_replaying(self):
        self.store.create_execution("run-3", self.tasks)
        self.store.transition("run-3", "research", "running", agent="researcher")
        self.assertEqual(self.store.recover_interrupted(), 1)
        record = self.store.get_execution("run-3")[0]
        self.assertEqual(record["status"], "failed")
        self.assertIn("manual retry required", record["reason"])
        self.assertEqual(self.store.recover_interrupted(), 0)

    def test_result_size_and_identifier_limits(self):
        self.store.create_execution("run-4", self.tasks)
        self.store.transition("run-4", "research", "running")
        with self.assertRaises(ValueError):
            self.store.transition("run-4", "research", "completed", result={"x": "x" * (64 * 1024)})
        with self.assertRaises(ValueError):
            self.store.create_execution(" " * 129, self.tasks)

    def test_orchestrator_persists_and_does_not_repeat_same_execution(self):
        calls = []
        registry = AgentRegistry((Agent(
            "researcher", ("research",), lambda task, deps: calls.append("ran") or {"ok": True}
        ),))
        orchestrator = AgentOrchestrator(
            registry, PermissionGate(lambda request: True), task_store=self.store
        )
        first = orchestrator.execute(self.tasks, execution_id="stable-run")
        second = orchestrator.execute(self.tasks, execution_id="stable-run")
        self.assertTrue(first.completed)
        self.assertTrue(second.completed)
        self.assertEqual(calls, ["ran"])
        self.assertEqual(self.store.get_execution("stable-run")[0]["status"], "completed")

    def test_cooperative_cancellation_occurs_before_handler(self):
        calls = []
        registry = AgentRegistry((Agent(
            "researcher", ("research",), lambda task, deps: calls.append("ran")
        ),))
        result = AgentOrchestrator(
            registry, PermissionGate(lambda request: True), task_store=self.store
        ).execute(self.tasks, execution_id="cancel-run", cancel_check=lambda: True)
        self.assertEqual(result.executions[0].status, "cancelled")
        self.assertEqual(calls, [])

    def test_history_events_and_health_check(self):
        self.store.create_execution("history-run", self.tasks)
        self.store.transition("history-run", "research", "running", agent="researcher")
        self.store.transition("history-run", "research", "failed", reason="controlled failure")
        summary = self.store.list_executions(status="failed", limit=10)
        self.assertEqual(summary[0]["execution_id"], "history-run")
        events = self.store.list_events("history-run")
        self.assertEqual([event["event"] for event in events],
                         ["execution_created", "task_transition", "task_transition"])
        health = self.store.health_check()
        self.assertTrue(health["healthy"])
        self.assertEqual(health["integrity"], "ok")
        self.assertEqual(health["status_counts"]["failed"], 1)

    def test_retry_requires_attribution_and_preserves_original_execution(self):
        self.store.create_execution("source-run", self.tasks)
        self.store.transition("source-run", "research", "running", agent="researcher")
        self.store.transition("source-run", "research", "failed", reason="temporary issue")
        self.assertTrue(self.store.prepare_retry(
            "source-run", "retry-run", ["research"], approved_by="operator-1"
        ))
        self.assertEqual(self.store.get_execution("source-run")[0]["status"], "failed")
        self.assertEqual(self.store.get_execution("retry-run")[0]["status"], "pending")
        retry_events = self.store.list_events("retry-run")
        self.assertEqual(retry_events[0]["event"], "retry_prepared")
        self.assertEqual(retry_events[0]["actor"], "operator-1")

    def test_completed_tasks_cannot_be_selected_for_retry(self):
        self.store.create_execution("done-run", self.tasks)
        self.store.transition("done-run", "research", "running")
        self.store.transition("done-run", "research", "completed", result={"ok": True})
        with self.assertRaisesRegex(ValueError, "non-completed terminal"):
            self.store.prepare_retry("done-run", "bad-retry", ["research"], approved_by="operator-1")


if __name__ == "__main__":
    unittest.main()
