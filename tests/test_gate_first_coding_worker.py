import hashlib
import tempfile
import unittest
from pathlib import Path

from automation.agent_execution_spec import AgentExecutionSpec
from automation.gate_first_coding_worker import GateFirstCodingWorker, GateFirstCodingWorkerError
from automation.gate_first_worker_authorization import GateFirstWorkerAuthorizer
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.sandbox_executor import SandboxExecutionProfile, SandboxExecutionResult
from core.sandbox_policy import SandboxPolicy


class FakeGateExecutor:
    def __init__(self, *, fail=False):
        self.fail = fail

    def execute(self, *, task, worker_id, execution_spec, profile,
                cancellation_check, lifecycle_callback):
        self.assertions = (task.task_id, worker_id, execution_spec.spec_id, profile.spec_id)
        self.assertFalse(cancellation_check())
        container_id = "a" * 64
        lifecycle_callback("task.sandbox.started", container_id, None)
        if self.fail:
            lifecycle_callback("task.sandbox.failed", container_id, None)
            raise RuntimeError("simulated executor failure")
        result = SandboxExecutionResult(
            exit_code=0, stdout=b"created patch", stderr=b"",
            duration_seconds=0.25, timed_out=False,
            output_truncated=False, container_id=container_id,
        )
        lifecycle_callback("task.sandbox.completed", container_id, result)
        return result


class GateFirstCodingWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "worker.sqlite3"))
        self.spec = AgentExecutionSpec(
            spec_id="coding-worker-v1", role="coder",
            instructions="Implement only the approved change",
            capabilities=("sandbox.execute",),
            approval_policy="not_requested",
        )
        self.registry = {self.spec.spec_id: self.spec}
        self.owner_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action == "task:create",
            execution_spec_resolver=self.registry.get,
        )
        self.authorizer = GateFirstWorkerAuthorizer(self.store, service_actor_id="gate-worker")
        self.runtime = TaskRuntime(
            self.store, authorize=self.authorizer,
            execution_spec_resolver=self.registry.get,
        )
        self.task = self.owner_runtime.enqueue(
            actor_id="alice", idempotency_key="gate-worker-success",
            name="approved-coding-task",
            steps=[{"name": "execute", "action": "emit", "argument": "approved"}],
            agent_execution_spec_id=self.spec.spec_id,
        )

    def _profile(self, spec, digest):
        self.assertEqual(spec.spec_id, self.spec.spec_id)
        self.assertEqual(len(digest), 64)
        return SandboxExecutionProfile(
            spec_id=spec.spec_id,
            image="example.test/yuki@sha256:" + "b" * 64,
            policy=SandboxPolicy(timeout_seconds=600),
            command=("python", "-m", "yuki_coder"),
            workspace_resolver=lambda task: "/workspace",
        )

    def test_claim_execute_persist_evidence_and_complete(self):
        executor = FakeGateExecutor()
        persisted = {}
        def persist(task, result):
            payload = result.stdout + result.stderr
            persisted["payload"] = payload
            return {
                "reference": "evidence://task/" + task.task_id,
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=executor,
            profile_resolver=self._profile, evidence_persister=persist,
            lease_seconds=90, renew_before_seconds=30,
        )
        completed = worker.run_once()
        self.assertEqual(completed.state, "succeeded")
        self.assertEqual(completed.result["status"], "succeeded")
        self.assertEqual(completed.result["evidence_sha256"], hashlib.sha256(b"created patch").hexdigest())
        events = self.runtime.events(actor_id="gate-worker", task_id=self.task.task_id)
        kinds = [event.kind for event in events]
        self.assertIn("task.sandbox.started", kinds)
        self.assertIn("task.sandbox.completed", kinds)
        self.assertIn("task.artifact", kinds)
        self.assertEqual(persisted["payload"], b"created patch")
        self.assertIsNone(worker.run_once())

    def test_profile_mismatch_fails_task_closed(self):
        def bad_profile(spec, digest):
            profile = self._profile(spec, digest)
            return SandboxExecutionProfile(
                spec_id="different-spec", image=profile.image,
                policy=profile.policy, command=profile.command,
                workspace_resolver=profile.workspace_resolver,
            )
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=bad_profile,
            evidence_persister=lambda task, result: {
                "reference": "evidence://unused", "sha256": "c" * 64,
            },
        )
        with self.assertRaises(GateFirstCodingWorkerError):
            worker.run_once()
        failed = self.store.get(self.task.task_id)
        self.assertEqual(failed.state, "failed")


if __name__ == "__main__":
    unittest.main()
