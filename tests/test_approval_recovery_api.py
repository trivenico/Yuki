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


class _Auth:
    def resolve_session(self, token):
        if token == "admin":
            return SimpleNamespace(user_id="operator-1", role="admin")
        if token == "member":
            return SimpleNamespace(user_id="member-1", role="user")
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

    def test_admin_can_list_and_resolve_candidate_without_retry(self):
        status, payload = self.request("GET", "/v1/approval-recovery")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["candidates"]), 1)
        candidate = payload["candidates"][0]
        self.assertNotIn("actor_hash", candidate)
        self.assertIn("ledger_status", candidate)
        self.assertEqual(candidate["ledger_status"], "not_configured")
        path = f"/v1/approval-recovery/{candidate['pending_id_hash']}/{candidate['started_event_id']}"
        status, result = self.request("POST", path, body=json.dumps({
            "decision": "not_executed",
            "reason": "Provider confirms the action did not occur",
        }).encode())
        self.assertEqual(status, 200)
        self.assertEqual(result["decision"], "not_executed")
        self.assertEqual(self.scanner.scan(), ())
        self.assertTrue(self.audit.verify_chain())

    def test_non_admin_and_unauthenticated_users_are_rejected(self):
        self.assertEqual(self.request("GET", "/v1/approval-recovery", token="member")[0], 403)
        self.assertEqual(self.request("GET", "/v1/approval-recovery", token="missing")[0], 401)

    def test_duplicate_json_keys_are_rejected(self):
        candidate = self.scanner.scan()[0]
        path = f"/v1/approval-recovery/{candidate.pending_id_hash}/{candidate.started_event_id}"
        body = (b'{"decision":"executed","decision":"not_executed",'
                b'"reason":"Verified provider execution receipt"}')
        self.assertEqual(self.request("POST", path, body=body)[0], 400)
        self.assertEqual(len(self.scanner.scan()), 1)

    def test_invalid_payload_and_repeated_resolution_are_rejected(self):
        candidate = self.scanner.scan()[0]
        path = f"/v1/approval-recovery/{candidate.pending_id_hash}/{candidate.started_event_id}"
        self.assertEqual(self.request("POST", path, body=b'{"decision":"retry","reason":"Do it"}')[0], 400)
        body = json.dumps({"decision": "executed",
                           "reason": "Verified external execution receipt"}).encode()
        self.assertEqual(self.request("POST", path, body=body)[0], 200)
        self.assertEqual(self.request("POST", path, body=body)[0], 404)


if __name__ == "__main__":
    unittest.main()
