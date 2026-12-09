import tempfile
import unittest
from pathlib import Path

from core.guarded_tool_runtime import GuardedToolRuntime
from core.pending_approvals import SQLitePendingApprovalStore
from core.structured_tool_approvals import StructuredToolApprovalService
from core.structured_tool_protocol import StructuredToolCall, StructuredToolProtocol


class AllowEcho:
    def authorize_tool(self, name):
        return name == "echo"


class AuditLog:
    def __init__(self, fail_on=None):
        self.events = []
        self.fail_on = fail_on

    def append(self, **event):
        if event["event_type"] == self.fail_on:
            raise OSError("audit unavailable")
        self.events.append(event)


class StructuredToolApprovalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.invocations = []
        runtime = GuardedToolRuntime(
            {"echo": lambda raw: self.invocations.append(raw) or raw},
            AllowEcho(),
        )
        self.protocol = StructuredToolProtocol(runtime)
        self.store = SQLitePendingApprovalStore(
            str(Path(self.tmp.name) / "pending.sqlite3")
        )
        self.audit = AuditLog()
        self.service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol, audit_log=self.audit
        )
        self.call = StructuredToolCall("call_1", "echo", {"message": "review me"})

    def request_one(self):
        return self.service.request((self.call,), actor="owner-1", session_id="conversation-1")[0]

    def test_approval_dispatches_exact_reviewed_tool_and_arguments(self):
        pending = self.request_one()
        seen = []
        outcome = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: seen.append(action) or True,
        )
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(seen[0]["tool_name"], "echo")
        self.assertEqual(seen[0]["arguments"], {"message": "review me"})
        self.assertEqual(len(self.invocations), 1)
        self.assertIn('"message":"review me"', self.invocations[0])
        self.assertEqual(
            [event["event_type"] for event in self.audit.events],
            ["requested", "approved", "executed"],
        )
        replay = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(replay.status, "pending_not_found")
        self.assertEqual(len(self.invocations), 1)

    def test_wrong_owner_cannot_preview_or_consume_approval(self):
        pending = self.request_one()
        confirm_calls = []
        outcome = self.service.approve(
            pending.pending_id, actor="owner-2", session_id="conversation-1",
            confirm=lambda action: confirm_calls.append(action) or True,
        )
        self.assertEqual(outcome.status, "pending_not_found")
        self.assertEqual(confirm_calls, [])
        rightful = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertTrue(rightful.ok)

    def test_wrong_conversation_cannot_preview_or_consume_approval(self):
        pending = self.request_one()
        confirm_calls = []
        outcome = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-2",
            confirm=lambda action: confirm_calls.append(action) or True,
        )
        self.assertEqual(outcome.status, "pending_not_found")
        self.assertEqual(confirm_calls, [])
        rightful = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertTrue(rightful.ok)

    def test_denial_consumes_pending_request_without_dispatch(self):
        pending = self.request_one()
        outcome = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: False,
        )
        self.assertEqual(outcome.status, "approval_denied")
        self.assertEqual(self.invocations, [])
        self.assertEqual(self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        ).status, "pending_not_found")

    def test_audit_failure_prevents_tool_execution(self):
        audit = AuditLog(fail_on="approved")
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol, audit_log=audit
        )
        pending = service.request(
            (self.call,), actor="owner-1", session_id="conversation-1"
        )[0]
        with self.assertRaises(OSError):
            service.approve(
                pending.pending_id, actor="owner-1", session_id="conversation-1",
                confirm=lambda action: True,
            )
        self.assertEqual(self.invocations, [])
        self.assertEqual(service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        ).status, "pending_not_found")

    def test_request_batch_is_cleaned_up_if_audit_fails(self):
        audit = AuditLog(fail_on="requested")
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol, audit_log=audit
        )
        with self.assertRaises(OSError):
            service.request(
                (self.call,), actor="owner-1", session_id="conversation-1"
            )
        # The service removes the pending item it created before propagating failure.
        self.assertEqual(len(audit.events), 0)


if __name__ == "__main__":
    unittest.main()
