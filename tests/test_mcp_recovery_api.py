import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.mcp_recovery import AuthenticatedMCPRecoveryAPI
from core.approval_audit import SQLiteApprovalAuditLog
from core.approval_recovery import ApprovalRecoveryScanner
from core.tool_execution_ledger import SQLiteToolExecutionLedger


class _Auth:
    def resolve_session(self, token):
        users = {
            "owner-admin-token-123456": SimpleNamespace(user_id="owner-1", role="admin"),
            "other-admin-token-123456": SimpleNamespace(user_id="owner-2", role="admin"),
            "member-token-1234567890": SimpleNamespace(user_id="owner-1", role="user"),
        }
        return users.get(token)


class MCPRecoveryAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.audit = SQLiteApprovalAuditLog(str(root / "audit.sqlite3"))
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite3"))
        self.scanner = ApprovalRecoveryScanner(self.audit, self.ledger)
        self.app = AuthenticatedMCPRecoveryAPI(None, _Auth(), self.scanner)
        self.candidate = self._add_candidate("owner-1", "a" * 64, "call_owner")
        self._add_candidate("owner-2", "b" * 64, "call_other")

    def _add_candidate(self, owner_id, execution_id, call_id):
        tool_name = "read_profile"
        arguments = {"profile_id": "123"}
        payload_hash = self.ledger._payload_hash(arguments)
        self.ledger.prepare(execution_id, call_id, tool_name, arguments)
        tool_hash = hashlib.sha256(tool_name.encode()).hexdigest()
        scope_hash = hashlib.sha256(json.dumps(
            ["provider", "account"], separators=(",", ":")
        ).encode()).hexdigest()[:32]
        self.audit.append(
            event_type="execution_started", pending_id=call_id,
            actor=owner_id, skill_id=f"mcp:{tool_hash}:{scope_hash}",
            payload_hash=payload_hash, execution_id=execution_id, call_id=call_id,
        )
        return self.scanner.scan()[-1]

    def request(self, method, path, *, token="owner-admin-token-123456", body=b""):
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

    def test_admin_lists_only_its_own_mcp_recovery_candidates(self):
        status, payload = self.request("GET", "/v1/integrations/mcp/recovery")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["candidates"]), 1)
        self.assertEqual(payload["candidates"][0]["pending_id_hash"], self.candidate.pending_id_hash)
        self.assertNotIn("actor_hash", payload["candidates"][0])
        self.assertNotIn("execution_id", payload["candidates"][0])

    def test_admin_cannot_resolve_another_owners_candidate(self):
        path = f"/v1/integrations/mcp/recovery/{self.candidate.pending_id_hash}/{self.candidate.started_event_id}"
        status, payload = self.request(
            "POST", path, token="other-admin-token-123456",
            body=json.dumps({"decision": "unresolved", "reason": "Keep fenced pending provider review"}).encode(),
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "recovery_candidate_not_found")

    def test_owner_admin_can_record_explicit_unresolved_decision(self):
        path = f"/v1/integrations/mcp/recovery/{self.candidate.pending_id_hash}/{self.candidate.started_event_id}"
        status, payload = self.request(
            "POST", path,
            body=json.dumps({"decision": "unresolved", "reason": "Provider evidence is not yet available"}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["resolved"])
        self.assertEqual(payload["decision"], "unresolved")
        self.assertTrue(self.audit.verify_chain())

    def test_final_decision_requires_configured_provider_receipt_verifier(self):
        path = f"/v1/integrations/mcp/recovery/{self.candidate.pending_id_hash}/{self.candidate.started_event_id}"
        status, payload = self.request(
            "POST", path,
            body=json.dumps({
                "decision": "executed", "reason": "Remote provider receipt supplied",
                "provider_receipt": "provider-signed-receipt",
            }).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "recovery_not_authorized")
        self.assertTrue(self.audit.verify_chain())
        self.assertEqual(len(self.scanner.scan()), 2)

    def test_non_admin_is_rejected(self):
        status, payload = self.request(
            "GET", "/v1/integrations/mcp/recovery", token="member-token-1234567890",
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "administrator_required")

    def test_duplicate_json_keys_are_rejected(self):
        path = f"/v1/integrations/mcp/recovery/{self.candidate.pending_id_hash}/{self.candidate.started_event_id}"
        status, payload = self.request(
            "POST", path,
            body=b'{"decision":"unresolved","decision":"executed","reason":"Keep pending provider review"}',
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "invalid_request")


if __name__ == "__main__":
    unittest.main()
