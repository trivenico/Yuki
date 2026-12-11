from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.conversation_tool_recovery import AuthenticatedConversationToolRecoveryAPI
from core.conversation_tool_recovery import ConversationToolRecoveryService
from core.conversation_tool_recovery_audit import SQLiteConversationToolRecoveryAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger


class _Auth:
    def resolve_session(self, token):
        if token == "admin":
            return SimpleNamespace(user_id="operator-1", role="admin")
        if token == "member":
            return SimpleNamespace(user_id="owner-1", role="user")
        return None


class _Store:
    def list_tool_recovery_status(self, *, owner_id, conversation_id, limit=50):
        if owner_id != "owner-1" or conversation_id != "conversation-123456":
            return []
        return [{"request_id": "request-1", "generation_status": "interrupted"}]


class ConversationToolRecoveryAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite"))
        self.audit = SQLiteConversationToolRecoveryAuditLog(str(root / "audit.sqlite"))
        self.store = _Store()
        self.recovery = ConversationToolRecoveryService(
            conversation_store=self.store, execution_ledger=self.ledger,
            audit_log=self.audit,
        )
        execution_id = self.recovery._execution_id(
            "owner-1", "conversation-123456", "request-1",
        )
        self.ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "private"})
        self.ledger.claim(execution_id, "call-1")
        self.app = AuthenticatedConversationToolRecoveryAPI(None, _Auth(), self.recovery)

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

    def test_admin_can_review_and_resolve_owner_scoped_candidate(self):
        prefix = "/v1/conversation-tool-recovery/owner-1/conversation-123456"
        status, payload = self.request("GET", prefix)
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["candidates"]), 1)
        candidate = payload["candidates"][0]
        path = (prefix + "/" + candidate["execution_id"] + "/" + candidate["call_id"])
        status, result = self.request("POST", path, body=json.dumps({
            "decision": "not_executed",
            "reason": "The durable ledger proves the handler never started.",
        }).encode())
        self.assertEqual(status, 200)
        self.assertFalse(result["replay_performed"])
        self.assertEqual(self.ledger.get(candidate["execution_id"], "call-1")["state"], "claimed")
        self.assertNotIn("output", result)
        self.assertNotIn("arguments", result)

    def test_admin_can_read_bounded_metadata_only_history(self):
        prefix = "/v1/conversation-tool-recovery/owner-1/conversation-123456"
        _, candidates = self.request("GET", prefix)
        candidate = candidates["candidates"][0]
        self.request("POST", prefix + "/" + candidate["execution_id"] + "/" + candidate["call_id"], body=json.dumps({
            "decision": "not_executed",
            "reason": "The durable ledger proves the handler never started.",
        }).encode())
        status, payload = self.request("GET", prefix + "/history")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["events"]), 1)
        event = payload["events"][0]
        self.assertEqual(event["decision"], "not_executed")
        self.assertNotIn("reason", event)
        self.assertNotIn("actor_id", event)
        self.assertNotIn("output", event)

    def test_non_admin_and_unauthenticated_requests_are_rejected(self):
        path = "/v1/conversation-tool-recovery/owner-1/conversation-123456"
        self.assertEqual(self.request("GET", path, token="member")[0], 403)
        self.assertEqual(self.request("GET", path, token="missing")[0], 401)
        self.assertEqual(self.request("GET", path + "/history", token="member")[0], 403)

    def test_unknown_owner_scope_does_not_return_another_owners_candidate(self):
        status, payload = self.request(
            "GET", "/v1/conversation-tool-recovery/other-owner/conversation-123456",
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["candidates"], [])


if __name__ == "__main__":
    unittest.main()
