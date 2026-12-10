import tempfile
import threading
import time
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.task_execution_runtime import TaskExecutionRuntime
from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.task_worker_deployment import TaskWorkerDeployment
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class _NoApprovals:
    def authorize_tool(self, name):
        return False


class TaskWorkerDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.store = TaskStore(root / "tasks.sqlite")
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite"))
        self.audit = SQLiteTaskToolAuditLog(str(root / "audit.sqlite"))
        protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
        loop = AgentExecutionLoop(
            lambda **kwargs: {"text": "completed", "tool_calls": {"tool_calls": []}},
            protocol,
        )
        self.runtime = TaskExecutionRuntime(
            task_store=self.store, execution_ledger=self.ledger,
            audit_log=self.audit, tool_protocol=protocol, agent_loop=loop,
            tool_definitions=[], worker_id="supervised-brain-worker",
        )

    def tearDown(self):
        self.runtime.close()

    def test_runtime_rejects_a_second_worker_deployment(self):
        first = TaskWorkerDeployment(self.runtime, poll_interval=0.01)
        self.assertIs(first.runtime, self.runtime)
        with self.assertRaisesRegex(ValueError, "already_has_worker_deployment"):
            TaskWorkerDeployment(self.runtime, poll_interval=0.01)

    def test_runtime_cannot_close_while_supervised_worker_is_alive(self):
        deployment = TaskWorkerDeployment(
            self.runtime, poll_interval=0.01, shutdown_timeout=2,
        )
        deployment.start()
        with self.assertRaisesRegex(RuntimeError, "must_stop_before_runtime_close"):
            self.runtime.close()
        self.assertEqual(self.runtime.health["status"], "ready")
        self.assertTrue(deployment.stop(timeout=2))
        self.runtime.close()
        self.assertEqual(self.runtime.health["status"], "closed")

    def test_construction_is_inert_and_start_processes_tasks(self):
        task = self.store.submit(
            "agent", {"user_text": "run this task"}, approval_required=False,
        )
        deployment = TaskWorkerDeployment(
            self.runtime, poll_interval=0.01, shutdown_timeout=2,
        )
        self.assertEqual(deployment.health["state"], "stopped")
        self.assertEqual(self.store.get(task["id"])["status"], "queued")
        deployment.start()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.store.get(task["id"])["status"] == "succeeded":
                break
            time.sleep(0.01)
        self.assertEqual(self.store.get(task["id"])["status"], "succeeded")
        self.assertTrue(deployment.stop(timeout=2))
        self.assertEqual(deployment.health["status"], "stopped")
        self.assertEqual(deployment.health["processed_tasks"], 1)

    def test_idle_worker_stops_without_claiming_or_leaking_thread(self):
        deployment = TaskWorkerDeployment(
            self.runtime, poll_interval=0.01, shutdown_timeout=2,
        )
        deployment.start()
        self.assertEqual(deployment.health["status"], "ready")
        self.assertTrue(deployment.stop(timeout=2))
        self.assertFalse(deployment.health["thread_alive"])
        self.assertEqual(self.store.list_tasks(), [])

    def test_start_is_idempotent_while_running_and_clean_stop_can_restart(self):
        deployment = TaskWorkerDeployment(self.runtime, poll_interval=0.02)
        deployment.start()
        thread = deployment._thread
        deployment.start()
        self.assertIs(deployment._thread, thread)
        self.assertTrue(deployment.stop(timeout=2))
        deployment.start()
        self.assertEqual(deployment.health["status"], "ready")
        self.assertTrue(deployment.stop(timeout=2))

    def test_unexpected_loop_errors_are_bounded_and_sanitized(self):
        attempted = threading.Event()
        calls = []
        def fail_worker():
            calls.append(1)
            attempted.set()
            raise RuntimeError("sensitive database path and task payload")
        self.runtime.run_once = fail_worker
        deployment = TaskWorkerDeployment(
            self.runtime, poll_interval=0.01,
            max_error_backoff=0.02, shutdown_timeout=2,
        )
        deployment.start()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and deployment.health["total_errors"] < 2:
            time.sleep(0.01)
        self.assertTrue(deployment.stop(timeout=2))
        health = deployment.health
        self.assertGreaterEqual(health["total_errors"], 2)
        self.assertEqual(health["last_error_type"], "RuntimeError")
        self.assertNotIn("sensitive", str(health))
        self.assertLessEqual(health["consecutive_errors"], health["total_errors"])

    def test_shutdown_timeout_keeps_runtime_open_until_inflight_poll_exits(self):
        entered = threading.Event()
        release = threading.Event()

        def blocked_poll():
            entered.set()
            release.wait(2)
            return None

        self.runtime.run_once = blocked_poll
        deployment = TaskWorkerDeployment(
            self.runtime, poll_interval=0.01, shutdown_timeout=0.1,
        )
        deployment.start()
        self.assertTrue(entered.wait(1))

        self.assertFalse(deployment.stop(timeout=0.01))
        self.assertEqual(deployment.health["state"], "stopping")
        self.assertTrue(deployment.health["thread_alive"])
        self.assertEqual(self.runtime.health["status"], "ready")

        release.set()
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and deployment.health["thread_alive"]:
            time.sleep(0.01)
        self.assertEqual(deployment.health["status"], "stopped")
        self.assertFalse(deployment.health["thread_alive"])
        self.assertEqual(self.runtime.health["status"], "ready")

        deployment.start()
        self.assertTrue(deployment.stop(timeout=1))

    def test_dead_worker_thread_is_not_mistaken_for_running(self):
        deployment = TaskWorkerDeployment(self.runtime)
        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        deployment._thread = dead
        deployment._state = "running"
        with self.assertRaisesRegex(RuntimeError, "thread_exited"):
            deployment.start()
        self.assertEqual(deployment.health["status"], "degraded")

    def test_invalid_bounds_and_closed_runtime_fail_closed(self):
        with self.assertRaises(ValueError):
            TaskWorkerDeployment(self.runtime, poll_interval=0)
        with self.assertRaises(ValueError):
            TaskWorkerDeployment(self.runtime, max_error_backoff=301)
        deployment = TaskWorkerDeployment(self.runtime)
        self.runtime.close()
        with self.assertRaisesRegex(RuntimeError, "not_ready"):
            deployment.start()


if __name__ == "__main__":
    unittest.main()
