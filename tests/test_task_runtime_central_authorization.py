import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.authorization import AuthorizationDecision, Principal
from core.authorization_gateway import AuthorizationGateway


class AllowPolicy:
    def authorize(self, request):
        return AuthorizationDecision(True, "decision-1", "revision-1", "allowed")


class TaskRuntimeCentralEvidenceTests(unittest.TestCase):
    def test_central_gateway_authorizes_evidence_staging_and_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            store = WorkflowRunStore(str(Path(directory) / "workflow.sqlite3"))
            audited = []
            gateway = AuthorizationGateway(
                AllowPolicy(), audit=lambda request, decision: audited.append(request.action),
            )
            runtime = TaskRuntime(
                store, authorization_gateway=gateway,
                principal_for_actor=lambda actor: Principal(actor, "human"),
                policy_revision="revision-1",
            )
            task = runtime.enqueue(
                actor_id="alice", idempotency_key="evidence-task",
                name="evidence", steps=[{
                    "name": "run", "action": "emit", "argument": "work",
                    "requires_approval": False,
                }],
            )
            claimed = store.claim_next(worker_id="worker-1")
            staged = runtime.stage_execution_evidence(
                actor_id="alice", task_id=task.task_id, content=b"bounded output",
            )
            self.assertEqual(staged.content, b"bounded output")
            self.assertIn("agent:evidence:stage", audited)
            self.assertEqual(
                runtime.list_recoverable_execution_evidence(actor_id="alice"),
                (),
            )
            runtime.complete(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, expected_lease_generation=claimed.lease_generation,
                worker_id="worker-1",
                result={"ok": True},
            )
            recovered = runtime.get_execution_evidence(
                actor_id="alice", task_id=task.task_id,
            )
            self.assertEqual(recovered.sha256, staged.sha256)
            self.assertIn("agent:evidence:recover:list", audited)
            self.assertIn("agent:evidence:recover", audited)


if __name__ == "__main__":
    unittest.main()
