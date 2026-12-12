import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.approval_recovery import AuthenticatedApprovalRecoveryAPI
from core.approval_audit import SQLiteApprovalAuditLog
from core.approval_recovery import ApprovalRecoveryScanner
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from core.auth import BuiltInAuthService


class _Auth:
    def resolve_session(self, token):
        if token == "admin":
            return SimpleNamespace(user_id="operator-1", role="admin", permissions=frozenset({"approval:recovery:resolve"}))
        if token == "member":
            return SimpleNamespace(user_id="member-1", role="user", permissions=frozenset())
        if token == "admin-no-permission":
            return SimpleNamespace(user_id="operator-2", role="admin", permissions=frozenset())
        return None


class ApprovalRecoveryAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        audit = SQLiteApprovalAuditLog(str(Path(self.tmp.name) / "approval.sqlite"))
        audit.append(event_type="execution_started", pending_id="opaque-pending",
                     actor="owner-1", skill_id="email.send")
        self.audit = audit
        self.scanner = ApprovalRecoveryScanner(audit)
        self.app = AuthenticatedApprovalRecoveryAPI(None, _Auth(), self.scanner)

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

    def test_admin_can_record_unresolved_review_without_retry(self):
        status, payload = self.request("GET", "/v1/approval-recovery")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["candidates"]), 1)
        candidate = payload["candidates"][0]
        self.assertNotIn("actor_hash", candidate)
        self.assertIn("ledger_status", candidate)
        self.assertEqual(candidate["ledger_status"], "not_configured")
        path = f"/v1/approval-recovery/{candidate['pending_id_hash']}/{candidate['started_event_id']}"
        status, result = self.request("POST", path, body=json.dumps({
            "decision": "unresolved",
            "reason": "Available evidence cannot establish the provider outcome.",
        }).encode())
        self.assertEqual(status, 200)
        self.assertEqual(result["decision"], "unresolved")
        self.assertEqual(len(self.scanner.scan()), 1)
        self.assertTrue(self.audit.verify_chain())

    def test_final_decision_is_rejected_without_durable_execution_evidence(self):
        candidate = self.scanner.scan()[0]
        path = f"/v1/approval-recovery/{candidate.pending_id_hash}/{candidate.started_event_id}"
        status, _ = self.request("POST", path, body=json.dumps({
            "decision": "not_executed",
            "reason": "Provider confirms the action did not occur.",
        }).encode())
        self.assertEqual(status, 409)
        self.assertEqual(len(self.scanner.scan()), 1)
        self.assertTrue(self.audit.verify_chain())

    def test_recovery_api_accepts_real_builtin_admin_session(self):
        auth = BuiltInAuthService(
            str(Path(self.tmp.name) / "real-auth.sqlite"),
            password_iterations=100_000,
        )
        auth.bootstrap_admin("recovery.admin", "A strong recovery password 2026!")
        session = auth.authenticate("recovery.admin", "A strong recovery password 2026!")
        app = AuthenticatedApprovalRecoveryAPI(None, auth, self.scanner)
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        asyncio.run(app({
            "type": "http", "method": "GET", "path": "/v1/approval-recovery",
            "query_string": b"",
            "headers": [(b"authorization", f"Bearer {session.token}".encode())],
        }, receive, send))
        self.assertEqual(sent[0]["status"], 200)
        payload = json.loads(sent[1]["body"])
        self.assertEqual(len(payload["candidates"]), 1)
        candidate = payload["candidates"][0]
        path = f"/v1/approval-recovery/{candidate['pending_id_hash']}/{candidate['started_event_id']}"
        body = json.dumps({
            "decision": "unresolved",
            "reason": "Real authenticated administrator records uncertainty.",
        }).encode()
        sent.clear()
        async def receive_post():
            return {"type": "http.request", "body": body, "more_body": False}
        asyncio.run(app({
            "type": "http", "method": "POST", "path": path, "query_string": b"",
            "headers": [(b"authorization", f"Bearer {session.token}".encode())],
        }, receive_post, send))
        self.assertEqual(sent[0]["status"], 200)

    def test_non_admin_and_unauthenticated_users_are_rejected(self):
        self.assertEqual(self.request("GET", "/v1/approval-recovery", token="member")[0], 403)
        self.assertEqual(self.request("GET", "/v1/approval-recovery", token="missing")[0], 401)

    def test_admin_role_without_recovery_permission_cannot_resolve(self):
        candidate = self.scanner.scan()[0]
        path = f"/v1/approval-recovery/{candidate.pending_id_hash}/{candidate.started_event_id}"
        body = json.dumps({
            "decision": "unresolved",
            "reason": "Insufficient evidence to establish the outcome.",
        }).encode()
        self.assertEqual(self.request("POST", path, token="admin-no-permission", body=body)[0], 403)
        self.assertEqual(len(self.scanner.scan()), 1)

    def test_client_cannot_override_operator_identity(self):
        candidate = self.scanner.scan()[0]
        path = f"/v1/approval-recovery/{candidate.pending_id_hash}/{candidate.started_event_id}"
        body = json.dumps({
            "decision": "unresolved",
            "reason": "Insufficient evidence to establish the outcome.",
            "operator_id": "forged-admin",
        }).encode()
        self.assertEqual(self.request("POST", path, body=body)[0], 400)
        self.assertEqual(len(self.scanner.scan()), 1)

    def test_duplicate_json_keys_are_rejected(self):
        candidate = self.scanner.scan()[0]
        path = f"/v1/approval-recovery/{candidate.pending_id_hash}/{candidate.started_event_id}"
        body = (b'{"decision":"executed","decision":"not_executed",'
                b'"reason":"Verified provider execution receipt"}')
        self.assertEqual(self.request("POST", path, body=body)[0], 400)
        self.assertEqual(len(self.scanner.scan()), 1)

    def test_invalid_decision_is_rejected_and_unresolved_review_is_recorded(self):
        candidate = self.scanner.scan()[0]
        path = f"/v1/approval-recovery/{candidate.pending_id_hash}/{candidate.started_event_id}"
        self.assertEqual(self.request("POST", path, body=b'{"decision":"retry","reason":"Do it"}')[0], 400)
        body = json.dumps({"decision": "unresolved",
                           "reason": "Evidence is insufficient to determine outcome."}).encode()
        self.assertEqual(self.request("POST", path, body=body)[0], 200)
        self.assertEqual(self.scanner.scan()[0].status, "unresolved")


if __name__ == "__main__":
    unittest.main()
