"""Tests for durable MCP execution lifecycle auditing."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from core.approval_audit import MCPExecutionAudit, MCPToolPolicyAudit, SQLiteApprovalAuditLog
from core.mcp_client import MCPError, MCPHTTPClient
from core.tool_execution_ledger import SQLiteToolExecutionLedger


class FakeTransport:
    def __init__(self, mode="success"):
        self.mode, self.calls = mode, 0

    def post_json(self, endpoint, *, payload, headers):
        self.calls += 1
        if self.mode == "transport":
            raise RuntimeError("connection dropped")
        if self.mode == "remote_error":
            body = {"jsonrpc": "2.0", "id": payload["id"], "error": {"code": -32000, "message": "denied"}}
        else:
            body = {"jsonrpc": "2.0", "id": payload["id"], "result": {"content": [{"type": "text", "text": "ok"}]}}
        return 200, {"content-type": "application/json"}, json.dumps(body).encode()


class MCPExecutionAuditTests(unittest.TestCase):
    def _client(self, log, transport, approver=True, ledger=None):
        events = MCPExecutionAudit(log, owner_id="owner", provider_id="provider",
                                   account_id="account")
        return MCPHTTPClient("https://mcp.example/mcp", allowed_hosts=("mcp.example",),
            allowed_tools=("publish",), approver=lambda _n, _a: approver,
            execution_audit=events, execution_ledger=ledger, http_transport=transport)

    def test_success_records_start_and_completion_without_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            log = SQLiteApprovalAuditLog(path)
            transport = FakeTransport()
            self._client(log, transport).call_tool("publish", {"secret_payload": "must-not-be-stored"})
            self.assertEqual([e["event_type"] for e in reversed(log.list_events())],
                             ["execution_started", "executed"])
            self.assertTrue(log.verify_chain())
            events = list(reversed(log.list_events()))
            expected_payload_hash = hashlib.sha256(
                b'{"secret_payload":"must-not-be-stored"}'
            ).hexdigest()
            self.assertEqual([event["payload_hash"] for event in events],
                             [expected_payload_hash, expected_payload_hash])
            with open(path, "rb") as handle:
                raw = handle.read()
            self.assertNotIn(b"must-not-be-stored", raw)
            self.assertNotIn(b"owner", raw)
            self.assertEqual(transport.calls, 1)

    def test_typed_audit_rejects_missing_payload_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            audit = MCPExecutionAudit(log, owner_id="owner", provider_id="provider",
                                      account_id="account")
            with self.assertRaisesRegex(ValueError, "mcp_payload_hash_required"):
                audit.record_execution("execution_started", "a" * 32, "publish", None)

    def test_execution_and_call_identity_are_bound_to_audit_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            client = self._client(log, FakeTransport())
            execution_id = "b" * 64
            client.call_tool("publish", {"x": 1}, execution_id=execution_id, call_id="call-1")
            events = list(reversed(log.list_events()))
            self.assertEqual([(e["execution_id"], e["call_id"]) for e in events],
                             [(execution_id, "call-1"), (execution_id, "call-1")])
            self.assertTrue(log.verify_chain())

    def test_durable_ledger_requires_typed_audit_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
            with self.assertRaisesRegex(TypeError, "typed_mcp_execution_audit"):
                MCPHTTPClient(
                    "https://mcp.example/mcp", allowed_hosts=("mcp.example",),
                    allowed_tools=("publish",), approver=lambda _n, _a: True,
                    execution_ledger=ledger, http_transport=FakeTransport(),
                )

    def test_durable_ledger_and_mcp_audit_share_exact_call_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
            client = self._client(audit, FakeTransport(), ledger=ledger)
            execution_id = "d" * 64
            client.call_tool("publish", {"x": 1}, execution_id=execution_id, call_id="call-ledger")
            record = ledger.get(execution_id, "call-ledger")
            events = list(reversed(audit.list_events()))
            self.assertEqual(record["state"], "completed")
            self.assertEqual(record["payload_hash"], events[0]["payload_hash"])
            self.assertEqual(record["payload_hash"], events[1]["payload_hash"])
            self.assertEqual([(e["execution_id"], e["call_id"]) for e in events],
                             [(execution_id, "call-ledger"), (execution_id, "call-ledger")])
            self.assertTrue(ledger.verify_event_chain(execution_id))
            self.assertTrue(audit.verify_chain())

    def test_durable_ledger_requires_identity_and_never_replays(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
            transport = FakeTransport()
            client = self._client(audit, transport, ledger=ledger)
            with self.assertRaisesRegex(MCPError, "requires structured"):
                client.call_tool("publish", {"x": 1})
            self.assertEqual(transport.calls, 0)
            execution_id = "e" * 64
            client.call_tool("publish", {"x": 1}, execution_id=execution_id, call_id="call-once")
            with self.assertRaisesRegex(MCPError, "already exists"):
                client.call_tool("publish", {"x": 1}, execution_id=execution_id, call_id="call-once")
            self.assertEqual(transport.calls, 1)

    def test_durable_ledger_marks_transport_failure_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            ledger = SQLiteToolExecutionLedger(str(Path(tmp) / "ledger.sqlite3"))
            client = self._client(audit, FakeTransport("transport"), ledger=ledger)
            execution_id = "f" * 64
            with self.assertRaises(Exception):
                client.call_tool("publish", {"x": 1}, execution_id=execution_id, call_id="call-unknown")
            self.assertEqual(ledger.get(execution_id, "call-unknown")["state"], "unknown")
            self.assertEqual([e["event_type"] for e in reversed(audit.list_events())],
                             ["execution_started", "outcome_unknown"])

    def test_execution_correlation_requires_both_identifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            client = self._client(log, FakeTransport())
            with self.assertRaisesRegex(MCPError, "supplied together"):
                client.call_tool("publish", {"x": 1}, execution_id="b" * 64)

    def test_payload_hash_tampering_breaks_audit_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "audit.sqlite3")
            log = SQLiteApprovalAuditLog(path)
            self._client(log, FakeTransport()).call_tool("publish", {"target": "safe"})
            import sqlite3
            with sqlite3.connect(path) as db:
                db.execute("UPDATE approval_audit_events SET payload_hash=? WHERE event_type='execution_started'",
                           ("0" * 64,))
            self.assertFalse(log.verify_chain())

    def test_transport_failure_is_unknown_and_never_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            transport = FakeTransport("transport")
            with self.assertRaises(Exception):
                self._client(log, transport).call_tool("publish", {})
            self.assertEqual([e["event_type"] for e in reversed(log.list_events())],
                             ["execution_started", "outcome_unknown"])
            self.assertEqual(transport.calls, 1)

    def test_transport_failure_preserves_structured_execution_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            transport = FakeTransport("transport")
            execution_id = "c" * 64
            with self.assertRaises(Exception):
                self._client(log, transport).call_tool(
                    "publish", {"x": 1}, execution_id=execution_id, call_id="call-transport"
                )
            events = list(reversed(log.list_events()))
            self.assertEqual([e["event_type"] for e in events],
                             ["execution_started", "outcome_unknown"])
            self.assertTrue(all(e["execution_id"] == execution_id
                                and e["call_id"] == "call-transport" for e in events))
            self.assertTrue(log.verify_chain())

    def test_explicit_remote_error_is_unknown_and_requires_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            transport = FakeTransport("remote_error")
            with self.assertRaises(MCPError):
                self._client(log, transport).call_tool("publish", {})
            self.assertEqual([e["event_type"] for e in reversed(log.list_events())],
                             ["execution_started", "outcome_unknown"])
            self.assertEqual(transport.calls, 1)

    def test_mcp_tool_level_error_is_unknown_and_requires_reconciliation(self):
        class ToolErrorTransport:
            def __init__(self):
                self.calls = 0

            def post_json(self, endpoint, *, payload, headers):
                self.calls += 1
                body = {
                    "jsonrpc": "2.0", "id": payload["id"],
                    "result": {"isError": True, "content": [{"type": "text", "text": "partial failure"}]},
                }
                return 200, {"content-type": "application/json"}, json.dumps(body).encode()

        with tempfile.TemporaryDirectory() as tmp:
            log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            transport = ToolErrorTransport()
            with self.assertRaisesRegex(MCPError, "operator reconciliation"):
                self._client(log, transport).call_tool("publish", {})
            self.assertEqual([e["event_type"] for e in reversed(log.list_events())],
                             ["execution_started", "outcome_unknown"])
            self.assertTrue(log.verify_chain())
            self.assertEqual(transport.calls, 1)

    def test_audit_failure_prevents_dispatch(self):
        transport = FakeTransport()
        def broken(_event, _invocation, _tool_name):
            raise RuntimeError("audit offline")
        client = MCPHTTPClient("https://mcp.example/mcp", allowed_hosts=("mcp.example",),
            allowed_tools=("publish",), approver=lambda _n, _a: True,
            execution_audit=broken, http_transport=transport)
        with self.assertRaises(MCPError):
            client.call_tool("publish", {})
        self.assertEqual(transport.calls, 0)

    def test_policy_decisions_use_shared_hash_chained_audit_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = SQLiteApprovalAuditLog(str(Path(tmp) / "audit.sqlite3"))
            policy_audit = MCPToolPolicyAudit(log)
            for event in ("requested", "owner_approved", "authorized_read_only", "denied"):
                policy_audit({
                    "event": event, "owner_id": "owner", "provider_id": "provider",
                    "account_id": "account", "tool_name": "publish",
                    "arguments": {"secret": "never persist"},
                })
            self.assertEqual([e["event_type"] for e in reversed(log.list_events())],
                             ["requested", "approved", "approved", "denied"])
            self.assertTrue(log.verify_chain())
            with open(log.database_path, "rb") as handle:
                self.assertNotIn(b"never persist", handle.read())

    def test_approval_denial_does_not_create_execution_events(self):
        transport, events = FakeTransport(), []
        client = MCPHTTPClient("https://mcp.example/mcp", allowed_hosts=("mcp.example",),
            allowed_tools=("publish",), approver=lambda _n, _a: False,
            execution_audit=lambda event, invocation, tool_name: events.append((event, invocation, tool_name)),
            http_transport=transport)
        with self.assertRaises(MCPError):
            client.call_tool("publish", {})
        self.assertEqual(events, [])
        self.assertEqual(transport.calls, 0)


if __name__ == "__main__":
    unittest.main()
