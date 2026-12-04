"""Tests for the task-bound tenant TaskRuntime read adapter."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from automation.task_ownership import TaskOwnerContext
from automation.tenant_task_runtime import TenantTaskRuntime
from automation.tenant_workflow_store import TenantWorkflowRunStore
from automation.workflow_store import WorkflowRunStore
from core.task_invocation_guard import TaskInvocationGuard


class TenantTaskRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.legacy_store = WorkflowRunStore(str(Path(self.temp.name) / "tasks.sqlite3"))
        self.store = TenantWorkflowRunStore(self.legacy_store)
        self.owner = TaskOwnerContext("tenant-a", "principal-a")
        self.created = self.store.create(
            owner=self.owner,
            idempotency_key="guard-test",
            workflow_name="research",
            definition=[{
                "name": "report", "action": "emit",
                "argument": "safe", "requires_approval": False,
            }],
        )
        self.claimed = self.store.claim_next(
            owner=self.owner, worker_id="worker-a", lease_seconds=60,
        )
        self.runtime = TenantTaskRuntime(
            self.store,
            owner=self.owner,
            task_id=self.created.run.run_id,
            authorize=lambda actor, action, task: (
                actor == "service-a" and action in {
                    "task:read", "task:progress", "task:lease:renew",
                    "task:complete", "task:fail",
                } and task == self.created.run.run_id
            ),
            worker_id="worker-a",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_existing_task_invocation_guard_reads_tenant_owned_lease(self):
        guard = TaskInvocationGuard(
            self.runtime,
            service_actor_id="service-a",
            task_id=self.created.run.run_id,
            worker_id="worker-a",
            expected_attempts=1,
        )
        self.assertIs(guard(), True)

    def test_unauthorized_service_actor_fails_closed(self):
        guard = TaskInvocationGuard(
            self.runtime,
            service_actor_id="not-authorized",
            task_id=self.created.run.run_id,
            worker_id="worker-a",
            expected_attempts=1,
        )
        self.assertIs(guard(), False)

    def test_task_bound_view_cannot_read_another_task(self):
        with self.assertRaises(KeyError):
            self.runtime.get(actor_id="service-a", task_id="other-task")

    def test_runtime_progress_renewal_and_completion_use_tenant_store(self):
        progress = self.runtime.record_progress(
            actor_id="service-a", task_id=self.created.run.run_id,
            expected_version=self.claimed.run.version,
            message="worker started", percent=25,
        )
        self.assertEqual(progress.version, self.claimed.run.version + 1)
        renewed = self.runtime.renew_lease(
            actor_id="service-a", task_id=self.created.run.run_id,
            worker_id="worker-a", expected_version=progress.version,
            lease_seconds=90,
        )
        self.assertEqual(renewed.version, progress.version + 1)
        completed = self.runtime.complete(
            actor_id="service-a", task_id=self.created.run.run_id,
            worker_id="worker-a", expected_version=renewed.version,
            result={"ok": True},
        )
        self.assertEqual(completed.state, "succeeded")
        self.assertIsNone(completed.lease_owner)
        events = self.store.events(owner=self.owner, run_id=self.created.run.run_id)
        self.assertEqual(
            [event.kind for event in events],
            ["task.progress", "task.completed"],
        )

    def test_guard_fails_after_tenant_task_is_cancelled(self):
        self.store.cancel(
            owner=self.owner,
            run_id=self.created.run.run_id,
            actor_id=self.owner.owner_principal_id,
            expected_version=self.claimed.run.version,
        )
        guard = TaskInvocationGuard(
            self.runtime,
            service_actor_id="service-a",
            task_id=self.created.run.run_id,
            worker_id="worker-a",
            expected_attempts=1,
        )
        self.assertIs(guard(), False)


if __name__ == "__main__":
    unittest.main()
