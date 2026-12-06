import tempfile
import unittest
from pathlib import Path

from automation.agent_execution_spec import AgentExecutionSpec
from automation.gate_first_worker_authorization import GateFirstWorkerAuthorizer
from automation.task_lease_guard import TaskLeaseGuard
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class GateFirstWorkerAuthorizerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "gate-worker.sqlite3"))
        self.spec = AgentExecutionSpec(
            spec_id="gate-coder-v1",
            role="coder",
            instructions="Execute only the approved sandbox task",
            capabilities=("sandbox.execute",),
            approval_policy="not_requested",
        )
        self.registry = {self.spec.spec_id: self.spec}
        self.owner_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action == "task:create",
            execution_spec_resolver=self.registry.get,
        )
        self.authorizer = GateFirstWorkerAuthorizer(
            self.store, service_actor_id="gate-worker",
        )
        self.worker_runtime = TaskRuntime(
            self.store,
            authorize=self.authorizer,
            execution_spec_resolver=self.registry.get,
        )

    def test_claim_and_lease_watchdog_are_scoped_to_bound_running_tasks(self):
        task = self.owner_runtime.enqueue(
            actor_id="alice",
            idempotency_key="gate-worker-task",
            name="coding",
            steps=[{"name": "execute", "action": "emit", "argument": "run"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        claimed = self.worker_runtime.claim_next_executable(
            actor_id="gate-worker", worker_id="gate-worker", lease_seconds=30,
        )
        self.assertEqual(claimed.task_id, task.task_id)
        self.assertTrue(self.authorizer("gate-worker", "task:read", task.task_id))
        self.assertTrue(self.authorizer("gate-worker", "task:lease:renew", task.task_id))

        guard = TaskLeaseGuard(
            self.worker_runtime,
            actor_id="gate-worker",
            task_id=task.task_id,
            worker_id="gate-worker",
            expected_owner_id="alice",
            lease_seconds=60,
            renew_before_seconds=59,
        )
        self.assertFalse(guard())
        renewed = self.store.get(task.task_id)
        self.assertGreater(renewed.version, claimed.version)
        self.assertEqual(renewed.lease_owner, "gate-worker")

    def test_sandbox_lifecycle_events_are_journaled_for_current_executable_lease(self):
        task = self.owner_runtime.enqueue(
            actor_id="alice",
            idempotency_key="gate-worker-lifecycle",
            name="coding",
            steps=[{"name": "execute", "action": "emit", "argument": "run"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        claimed = self.worker_runtime.claim_next_executable(
            actor_id="gate-worker", worker_id="gate-worker", lease_seconds=30,
        )
        self.assertEqual(claimed.task_id, task.task_id)
        payload = {
            "container_id": "a" * 64,
            "timed_out": False,
            "output_truncated": False,
            "cancelled": False,
            "stdout_sha256": "b" * 64,
            "stderr_sha256": "c" * 64,
        }
        started = self.worker_runtime.record_sandbox_lifecycle(
            actor_id="gate-worker", task_id=task.task_id,
            worker_id="gate-worker", expected_version=claimed.version,
            kind="task.sandbox.started", payload=payload,
        )
        self.assertGreater(started.version, claimed.version)
        events = self.worker_runtime.events(actor_id="gate-worker", task_id=task.task_id)
        self.assertEqual(events[-1].kind, "task.sandbox.started")
        self.assertEqual(events[-1].payload["container_id"], "a" * 64)
        with self.assertRaises(ValueError):
            self.worker_runtime.record_sandbox_lifecycle(
                actor_id="gate-worker", task_id=task.task_id,
                worker_id="gate-worker", expected_version=started.version,
                kind="task.sandbox.completed", payload={"container_id": "short"},
            )
        with self.assertRaises(PermissionError):
            self.worker_runtime.record_sandbox_lifecycle(
                actor_id="other-worker", task_id=task.task_id,
                worker_id="gate-worker", expected_version=started.version,
                kind="task.sandbox.completed", payload=payload,
            )

    def test_sandbox_lifecycle_rejects_non_finite_duration_and_expired_lease(self):
        task = self.owner_runtime.enqueue(
            actor_id="alice",
            idempotency_key="gate-worker-lifecycle-invalid",
            name="coding",
            steps=[{"name": "execute", "action": "emit", "argument": "run"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        claimed = self.worker_runtime.claim_next_executable(
            actor_id="gate-worker", worker_id="gate-worker", lease_seconds=30,
        )
        permissive_runtime = TaskRuntime(self.store, authorize=lambda actor, action, task_id: True)
        invalid_payload = {
            "container_id": "d" * 64,
            "duration_seconds": float("nan"),
            "exit_code": 1,
        }
        with self.assertRaises(ValueError):
            permissive_runtime.record_sandbox_lifecycle(
                actor_id="gate-worker", task_id=task.task_id,
                worker_id="gate-worker", expected_version=claimed.version,
                kind="task.sandbox.failed", payload=invalid_payload,
            )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at = ? WHERE run_id = ?",
                ("2000-01-01T00:00:00+00:00", task.task_id),
            )
        with self.assertRaises(Exception):
            permissive_runtime.record_sandbox_lifecycle(
                actor_id="gate-worker", task_id=task.task_id,
                worker_id="gate-worker", expected_version=claimed.version,
                kind="task.sandbox.failed",
                payload={"container_id": "d" * 64, "duration_seconds": 1.0, "exit_code": 1},
            )

    def test_generic_or_unbound_tasks_are_not_readable_or_mutable(self):
        generic = self.store.create(
            idempotency_key="generic-task",
            workflow_name="generic",
            definition=[{"name": "emit", "action": "emit", "argument": "x"}],
        )
        self.assertFalse(self.authorizer("gate-worker", "task:read", generic.run_id))
        self.assertFalse(self.authorizer("gate-worker", "task:complete", generic.run_id))
        self.assertFalse(self.authorizer("gate-worker", "task:lease:renew", generic.run_id))

    def test_expired_or_malformed_lease_is_denied(self):
        task = self.owner_runtime.enqueue(
            actor_id="alice",
            idempotency_key="gate-worker-expired-lease",
            name="coding",
            steps=[{"name": "execute", "action": "emit", "argument": "run"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        claimed = self.worker_runtime.claim_next_executable(
            actor_id="gate-worker", worker_id="gate-worker", lease_seconds=30,
        )
        self.assertEqual(claimed.task_id, task.task_id)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at = ? WHERE run_id = ?",
                ("2000-01-01T00:00:00+00:00", task.task_id),
            )
        self.assertFalse(self.authorizer("gate-worker", "task:read", task.task_id))
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at = ? WHERE run_id = ?",
                ("not-a-timestamp", task.task_id),
            )
        self.assertFalse(self.authorizer("gate-worker", "task:fail", task.task_id))

    def test_running_task_with_another_workers_lease_is_denied(self):
        task = self.owner_runtime.enqueue(
            actor_id="alice",
            idempotency_key="gate-worker-foreign-lease",
            name="coding",
            steps=[{"name": "execute", "action": "emit", "argument": "run"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        claimed = self.store.claim_next_executable(
            worker_id="different-worker",
            spec_validator=lambda spec_id, digest: (True, False),
        )
        self.assertEqual(claimed.run_id, task.task_id)
        self.assertFalse(self.authorizer("gate-worker", "task:read", task.task_id))
        self.assertFalse(self.authorizer("gate-worker", "task:complete", task.task_id))

    def test_actor_action_and_task_scope_fail_closed(self):
        task = self.owner_runtime.enqueue(
            actor_id="alice",
            idempotency_key="gate-worker-task-scope",
            name="coding",
            steps=[{"name": "execute", "action": "emit", "argument": "run"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        claimed = self.worker_runtime.claim_next_executable(
            actor_id="gate-worker", worker_id="gate-worker",
        )
        self.assertEqual(claimed.task_id, task.task_id)
        self.assertFalse(self.authorizer("other-worker", "task:read", task.task_id))
        self.assertFalse(self.authorizer("gate-worker", "task:create", ""))
        self.assertFalse(self.authorizer("gate-worker", "task:claim", task.task_id))
        self.assertFalse(self.authorizer("gate-worker", "task:read", ""))
        self.assertFalse(self.authorizer("gate-worker", "task:read", "missing-task"))


if __name__ == "__main__":
    unittest.main()
