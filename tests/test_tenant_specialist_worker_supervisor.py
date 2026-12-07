"""Tests for tenant-aware specialist worker supervision."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import automation.tenant_specialist_worker_supervisor as supervisor_module
from pathlib import Path

from automation.task_ownership import TaskOwnerContext
from automation.tenant_specialist_worker import TenantSpecialistTaskWorker
from automation.tenant_specialist_worker_supervisor import TenantSpecialistWorkerSupervisor
from automation.tenant_workflow_store import TenantWorkflowRunStore
from automation.workflow_store import WorkflowRunStore


class TenantSpecialistWorkerSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        legacy = WorkflowRunStore(str(Path(self.temp.name) / "tasks.sqlite3"))
        self.store = TenantWorkflowRunStore(legacy)
        self.owner_a = TaskOwnerContext("tenant-a", "principal-a")
        self.owner_b = TaskOwnerContext("tenant-b", "principal-b")
        self.authorize = lambda actor, action, task: (
            actor == "worker-service" and action in {
                "task:read", "task:complete", "task:fail",
                "task:progress", "task:artifact", "task:lease:renew",
            }
        )

    def tearDown(self):
        self.temp.cleanup()

    def enqueue(self, owner, key):
        return self.store.create(
            owner=owner, idempotency_key=key,
            workflow_name="agent-research-job",
            definition=[{
                "name": "report", "action": "emit", "argument": key,
                "requires_approval": False,
            }],
        )

    def worker(self, owner, worker_id):
        return TenantSpecialistTaskWorker(
            self.store, owner=owner, worker_id=worker_id,
            service_actor_id="worker-service", authorize=self.authorize,
            handlers={"research": lambda text: "result:" + text},
        )

    def test_supervisor_processes_each_worker_only_in_its_owner_scope(self):
        task_a = self.enqueue(self.owner_a, "owned-a")
        task_b = self.enqueue(self.owner_b, "owned-b")
        supervisor = TenantSpecialistWorkerSupervisor(
            [self.worker(self.owner_a, "worker-a"),
             self.worker(self.owner_b, "worker-b")],
            idle_sleep_seconds=0.01,
        )
        thread = threading.Thread(target=supervisor.run_until_shutdown)
        thread.start()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            a = self.store.get(owner=self.owner_a, run_id=task_a.run.run_id)
            b = self.store.get(owner=self.owner_b, run_id=task_b.run.run_id)
            if a.run.state == "succeeded" and b.run.state == "succeeded":
                break
            time.sleep(0.01)
        supervisor.request_shutdown()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.store.get(owner=self.owner_a, run_id=task_a.run.run_id).run.state, "succeeded")
        self.assertEqual(self.store.get(owner=self.owner_b, run_id=task_b.run.run_id).run.state, "succeeded")
        health = supervisor.health_snapshot()
        self.assertEqual(health["lifecycle_state"], "shutdown_requested")
        self.assertEqual(health["claimed_task_count"], 2)
        supervisor.close()
        self.assertEqual(supervisor.health_snapshot()["lifecycle_state"], "closed")

    def test_worker_exception_is_isolated_from_other_tenant_workers(self):
        task_b = self.enqueue(self.owner_b, "worker-b-survives")
        worker_a = self.worker(self.owner_a, "worker-a")
        worker_b = self.worker(self.owner_b, "worker-b")
        worker_a.run_once = lambda: (_ for _ in ()).throw(RuntimeError("private failure"))
        supervisor = TenantSpecialistWorkerSupervisor(
            [worker_a, worker_b], idle_sleep_seconds=0.01,
        )
        thread = threading.Thread(target=supervisor.run_until_shutdown)
        thread.start()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            current = self.store.get(owner=self.owner_b, run_id=task_b.run.run_id)
            if current.run.state == "succeeded":
                break
            time.sleep(0.01)
        supervisor.request_shutdown()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.store.get(owner=self.owner_b, run_id=task_b.run.run_id).run.state, "succeeded")
        health = supervisor.health_snapshot()
        self.assertGreaterEqual(health["worker_error_count"], 1)
        self.assertEqual(health["last_error_type"], "RuntimeError")
        self.assertEqual(health["health_state"], "degraded")
        supervisor.close()

    def test_workers_execute_concurrently_without_cross_tenant_sharing(self):
        task_a = self.enqueue(self.owner_a, "parallel-a")
        task_b = self.enqueue(self.owner_b, "parallel-b")
        started = {"a": threading.Event(), "b": threading.Event()}
        release = threading.Event()

        def handler_for(key):
            def handle(text):
                started[key].set()
                if not release.wait(2):
                    raise TimeoutError("parallel test release timed out")
                return "result:" + text
            return handle

        worker_a = TenantSpecialistTaskWorker(
            self.store, owner=self.owner_a, worker_id="worker-a",
            service_actor_id="worker-service", authorize=self.authorize,
            handlers={"research": handler_for("a")},
        )
        worker_b = TenantSpecialistTaskWorker(
            self.store, owner=self.owner_b, worker_id="worker-b",
            service_actor_id="worker-service", authorize=self.authorize,
            handlers={"research": handler_for("b")},
        )
        supervisor = TenantSpecialistWorkerSupervisor(
            [worker_a, worker_b], idle_sleep_seconds=0.01,
        )
        thread = threading.Thread(target=supervisor.run_until_shutdown)
        thread.start()
        both_started = started["a"].wait(2) and started["b"].wait(2)
        release.set()
        self.assertTrue(both_started, "both tenant workers should enter handlers concurrently")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            a = self.store.get(owner=self.owner_a, run_id=task_a.run.run_id)
            b = self.store.get(owner=self.owner_b, run_id=task_b.run.run_id)
            if a.run.state == "succeeded" and b.run.state == "succeeded":
                break
            time.sleep(0.01)
        supervisor.request_shutdown()
        thread.join(timeout=3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.store.get(owner=self.owner_a, run_id=task_a.run.run_id).run.state, "succeeded")
        self.assertEqual(self.store.get(owner=self.owner_b, run_id=task_b.run.run_id).run.state, "succeeded")
        supervisor.close()

    def test_partial_thread_start_failure_stops_already_started_workers(self):
        real_thread = threading.Thread
        starts = {"count": 0}

        class FailingSecondThread(real_thread):
            def start(self):
                starts["count"] += 1
                if starts["count"] == 2:
                    raise RuntimeError("simulated thread startup failure")
                return super().start()

        supervisor = TenantSpecialistWorkerSupervisor(
            [self.worker(self.owner_a, "worker-a"),
             self.worker(self.owner_b, "worker-b")],
            idle_sleep_seconds=0.01,
        )
        with patch.object(supervisor_module, "Thread", FailingSecondThread):
            with self.assertRaisesRegex(RuntimeError, "startup failure"):
                supervisor.run_until_shutdown()
        self.assertTrue(supervisor.health_snapshot()["shutdown_requested"])
        self.assertFalse(supervisor.health_snapshot()["running"])
        self.assertTrue(all(not thread.is_alive() for thread in supervisor._threads.values()))
        supervisor.close()

    def test_repeated_worker_failure_is_backed_off(self):
        worker = self.worker(self.owner_a, "worker-a")
        attempts = []
        def fail():
            attempts.append(time.monotonic())
            raise RuntimeError("private failure")
        worker.run_once = fail
        supervisor = TenantSpecialistWorkerSupervisor(
            [worker], idle_sleep_seconds=0.05,
        )
        thread = threading.Thread(target=supervisor.run_until_shutdown)
        thread.start()
        time.sleep(0.18)
        supervisor.request_shutdown()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertGreaterEqual(len(attempts), 2)
        self.assertLessEqual(len(attempts), 6)
        supervisor.close()

    def test_rejects_duplicate_worker_ids_and_legacy_worker_types(self):
        first = self.worker(self.owner_a, "worker-a")
        second = self.worker(self.owner_b, "worker-a")
        with self.assertRaisesRegex(ValueError, "unique"):
            TenantSpecialistWorkerSupervisor([first, second])
        with self.assertRaises(TypeError):
            TenantSpecialistWorkerSupervisor([object()])


if __name__ == "__main__":
    unittest.main()
