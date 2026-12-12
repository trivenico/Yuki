import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.task_tool_recovery import AuthenticatedTaskToolRecoveryAPI
from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.task_tool_recovery import TaskToolRecoveryError, TaskToolRecoveryService
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class _Auth:
    def resolve_session(self, token):
        if token == "admin":
            return SimpleNamespace(user_id="operator-1", role="admin")
        if token == "member":
            return SimpleNamespace(user_id="member-1", role="user")
        return None


class TaskToolRecoveryAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.tasks = TaskStore(root / "tasks.sqlite")
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite"))
        self.audit = SQLiteTaskToolAuditLog(str(root / "audit.sqlite"))
        self.task = self.tasks.submit(
            "handler", {"safe": True}, approval_required=False,
            owner_id="owner", session_id="session",
        )
        self.tasks.claim_next("worker")
        args = {"value": "safe"}
        action = {
            "kind": "structured_tool_call", "tool_name": "safe.read",
            "call_id": "call-1", "arguments": args,
        }
        pending = self.tasks.request_tool_approval(
            self.task["id"], "worker", action,
            owner_id="owner", session_id="session",
        )
        self.tasks.approve_tool_action(
            self.task["id"], owner_id="owner", session_id="session",
            action_digest=pending["action_digest"], approved_by="owner",
        )
        self.tasks.claim_next("worker")
        claimed = self.tasks.get_approved_tool_action(self.task["id"], "worker")
        self.execution_id = claimed["execution_id"]
        self.ledger.prepare(self.execution_id, "call-1", "safe.read", args)
        self.ledger.claim(self.execution_id, "call-1")
        self.audit(
            event="task_tool_execution_started", task_id=self.task["id"],
            worker_id="worker", execution_id=self.execution_id,
            action_digest=claimed["action_digest"], tool_name="safe.read",
        )
        self.recovery = TaskToolRecoveryService(
            task_store=self.tasks, execution_ledger=self.ledger, audit_log=self.audit,
        )
        self.app = AuthenticatedTaskToolRecoveryAPI(None, _Auth(), self.recovery)

    def request(self, method, path, *, token="admin", body=b""):
        messages = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []
        async def receive():
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        asyncio.run(self.app({
            "type": "http", "method": method, "path": path, "query_string": b"",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
        }, receive, send))
        return sent[0]["status"], json.loads(sent[1].get("body", b"{}") or b"{}")

    def test_admin_can_list_candidate_and_record_not_executed_without_replay(self):
        status, payload = self.request("GET", "/v1/task-tool-recovery")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["candidates"]), 1)
        candidate = payload["candidates"][0]
        path = f"/v1/task-tool-recovery/{candidate['task_id']}/{candidate['execution_id']}"
        status, result = self.request("POST", path, body=json.dumps({
            "decision": "not_executed",
            "reason": "Ledger remained claimed and handler was never started.",
        }).encode())
        self.assertEqual(status, 200)
        self.assertFalse(result["replay_performed"])
        self.assertEqual(result["decision"], "not_executed")
        self.assertEqual(self.ledger.get(self.execution_id, "call-1")["state"], "claimed")

    def test_member_and_unauthenticated_requests_are_rejected(self):
        self.assertEqual(self.request("GET", "/v1/task-tool-recovery", token="member")[0], 403)
        self.assertEqual(self.request("GET", "/v1/task-tool-recovery", token="missing")[0], 401)

    def test_recovery_evidence_failures_return_service_unavailable(self):
        candidate = self.recovery.scan()[0]
        path = f"/v1/task-tool-recovery/{candidate['task_id']}/{candidate['execution_id']}"
        evidence_errors = (
            "recovery_audit_receipt_pending_reconciliation",
            "recovery_audit_commit_mismatch",
            "recovery_audit_identity_mismatch",
            "recovery_audit_without_execution_fence",
            "ledger_result_not_verified",
            "ledger_result_identity_mismatch",
            "execution_ledger_commit_verification_failed",
        )
        for error in evidence_errors:
            with self.subTest(error=error):
                def fail_resolution(*args, _error=error, **kwargs):
                    raise TaskToolRecoveryError(_error)
                self.recovery.resolve = fail_resolution
                status, payload = self.request("POST", path, body=json.dumps({
                    "decision": "not_executed",
                    "reason": "Ledger remained claimed and handler was never started.",
                }).encode())
                self.assertEqual(status, 503)
                self.assertEqual(payload["error"], "recovery_evidence_unavailable")

    def test_duplicate_json_keys_are_rejected(self):
        candidate = self.recovery.scan()[0]
        path = f"/v1/task-tool-recovery/{candidate['task_id']}/{candidate['execution_id']}"
        body = (b'{"decision":"executed","decision":"not_executed",'
                b'"reason":"Ledger confirms action never started."}')
        self.assertEqual(self.request("POST", path, body=body)[0], 400)
        self.assertEqual(len(self.recovery.scan()), 1)


if __name__ == "__main__":
    unittest.main()
