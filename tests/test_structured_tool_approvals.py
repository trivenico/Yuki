import tempfile
import unittest
from pathlib import Path

from core.guarded_tool_runtime import GuardedToolRuntime
from core.pending_approvals import SQLitePendingApprovalStore
from core.approval_audit import SQLiteApprovalAuditLog
from core.structured_tool_approvals import StructuredToolApprovalService
from core.structured_tool_protocol import StructuredToolCall, StructuredToolProtocol
from core.tool_execution_ledger import SQLiteToolExecutionLedger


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
        self.ledger = SQLiteToolExecutionLedger(str(Path(self.tmp.name) / "execution.sqlite3"))
        self.service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol, audit_log=self.audit,
            execution_ledger=self.ledger,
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
            ["requested", "approved", "execution_started", "executed"],
        )
        replay = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(replay.status, "pending_not_found")
        self.assertEqual(len(self.invocations), 1)

    def test_approval_passes_recoverable_stable_execution_identity(self):
        class CapturingProtocol:
            def __init__(self):
                self.execution_ids = []
            def dispatch(self, envelope, *, execution_id=None):
                self.execution_ids.append(execution_id)
                from core.structured_tool_protocol import StructuredToolResult
                return (StructuredToolResult("call_1", "echo", "ok", "completed"),)

        protocol = CapturingProtocol()
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=protocol, audit_log=self.audit
        )
        pending = service.request((self.call,), actor="owner-1", session_id="conversation-1")[0]
        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(outcome.status, "completed")
        pending_hash = __import__("hashlib").sha256(pending.pending_id.encode()).hexdigest()
        expected = __import__("hashlib").sha256(
            ("yuki-approved-execution:v1:" + pending_hash).encode()
        ).hexdigest()
        self.assertEqual(protocol.execution_ids, [expected])

    def test_consumed_snapshot_must_match_the_confirmed_preview(self):
        import hashlib
        import json
        import sqlite3

        pending = self.request_one()

        def confirm_and_mutate(reviewed):
            # Simulate a concurrent database rewrite after preview but before
            # atomic consume. Recompute the unkeyed digest to model a writer
            # capable of changing both stored data and its checksum.
            changed_arguments = {"message": "different action"}
            changed_action = {
                "kind": "structured_tool_call",
                "tool_name": "echo",
                "call_id": "call_1",
                "arguments": changed_arguments,
            }
            args_json = json.dumps(
                changed_arguments, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
            action_json = json.dumps(
                changed_action, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
            with sqlite3.connect(self.store.database_path) as db:
                row = db.execute(
                    "SELECT skill_id, expires_at, actor_hash, session_hash "
                    "FROM pending_approvals WHERE pending_id = ?",
                    (pending.pending_id,),
                ).fetchone()
                digest = self.store._action_digest(
                    row[0], args_json, action_json, row[1], row[2], row[3],
                )
                db.execute(
                    "UPDATE pending_approvals SET arguments_json = ?, "
                    "action_json = ?, action_digest = ? WHERE pending_id = ?",
                    (args_json, action_json, digest, pending.pending_id),
                )
            return True

        outcome = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=confirm_and_mutate,
        )
        self.assertEqual(outcome.status, "invalid_approval_snapshot")
        self.assertEqual(self.invocations, [])
        self.assertEqual(
            [event["event_type"] for event in self.audit.events],
            ["requested", "invalid_snapshot"],
        )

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

    def test_dispatch_start_audit_failure_prevents_tool_execution(self):
        audit = AuditLog(fail_on="execution_started")
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol, audit_log=audit
        )
        pending = service.request(
            (self.call,), actor="owner-1", session_id="conversation-1"
        )[0]
        with self.assertRaisesRegex(OSError, "audit unavailable"):
            service.approve(
                pending.pending_id, actor="owner-1", session_id="conversation-1",
                confirm=lambda action: True,
            )
        self.assertEqual(self.invocations, [])
        self.assertEqual(
            [event["event_type"] for event in audit.events],
            ["requested", "approved"],
        )

    def test_completion_audit_failure_does_not_return_raw_tool_output(self):
        audit = AuditLog(fail_on="executed")
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol, audit_log=audit
        )
        pending = service.request(
            (self.call,), actor="owner-1", session_id="conversation-1"
        )[0]
        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(outcome.status, "recovery_required")
        self.assertEqual(outcome.result, {"audit": "unavailable"})
        self.assertEqual(len(self.invocations), 1)

    def test_dispatch_exception_is_recovery_required_not_retryable(self):
        class RaisingProtocol:
            def dispatch(self, envelope, *, execution_id=None):
                raise TimeoutError("remote side effect outcome unknown")

        pending = self.request_one()
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=RaisingProtocol(),
            audit_log=self.audit,
        )
        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(outcome.status, "recovery_required")
        self.assertEqual(
            [event["event_type"] for event in self.audit.events],
            ["requested", "approved", "execution_started", "outcome_unknown"],
        )
        replay = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(replay.status, "pending_not_found")

    def test_guarded_handler_failure_is_not_a_successful_execution(self):
        class FailingProtocol:
            def dispatch(self, envelope, *, execution_id=None):
                from core.structured_tool_protocol import StructuredToolResult
                return (StructuredToolResult("call_1", "echo", "The tool failed.", "failed"),)

        pending = self.request_one()
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=FailingProtocol(),
            audit_log=self.audit,
        )
        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(outcome.status, "recovery_required")
        self.assertEqual(
            [event["event_type"] for event in self.audit.events],
            ["requested", "approved", "execution_started", "outcome_unknown"],
        )

    def test_audit_anchor_failure_prevents_ledger_preparation_and_dispatch(self):
        audit = AuditLog(fail_on="execution_started")
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol, audit_log=audit,
            execution_ledger=self.ledger,
        )
        pending = service.request((self.call,), actor="owner-1", session_id="conversation-1")[0]
        pending_hash = __import__("hashlib").sha256(pending.pending_id.encode()).hexdigest()
        execution_id = __import__("hashlib").sha256(
            ("yuki-approved-execution:v1:" + pending_hash).encode()
        ).hexdigest()
        with self.assertRaisesRegex(OSError, "audit unavailable"):
            service.approve(
                pending.pending_id, actor="owner-1", session_id="conversation-1",
                confirm=lambda action: True,
            )
        self.assertIsNone(self.ledger.get(execution_id, "call_1"))
        self.assertEqual(self.invocations, [])

    def test_ledger_prepare_failure_leaves_recoverable_missing_record(self):
        from core.approval_recovery import ApprovalRecoveryScanner

        audit = SQLiteApprovalAuditLog(str(Path(self.tmp.name) / "prepare-failure-audit.sqlite3"))
        ledger = SQLiteToolExecutionLedger(str(Path(self.tmp.name) / "prepare-failure-ledger.sqlite3"))
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol,
            audit_log=audit, execution_ledger=ledger,
        )
        pending = service.request(
            (self.call,), actor="owner-1", session_id="conversation-1"
        )[0]

        def fail_prepare(*args, **kwargs):
            raise OSError("simulated ledger prepare failure")

        ledger.prepare = fail_prepare
        with self.assertRaisesRegex(OSError, "simulated ledger prepare failure"):
            service.approve(
                pending.pending_id, actor="owner-1", session_id="conversation-1",
                confirm=lambda action: True,
            )

        candidate = ApprovalRecoveryScanner(audit, ledger).scan()[0]
        self.assertEqual(candidate.ledger_status, "missing")
        self.assertEqual(candidate.ledger_records, ())
        self.assertEqual(self.invocations, [])
        self.assertTrue(audit.verify_chain())

    def test_approval_dispatch_records_completed_execution_in_ledger(self):
        pending = self.request_one()
        outcome = self.service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        pending_hash = __import__("hashlib").sha256(pending.pending_id.encode()).hexdigest()
        execution_id = __import__("hashlib").sha256(
            ("yuki-approved-execution:v1:" + pending_hash).encode()
        ).hexdigest()
        record = self.ledger.get(execution_id, "call_1")
        self.assertEqual(outcome.status, "completed")
        self.assertEqual(record["state"], "completed")
        self.assertEqual(record["tool_name"], "echo")
        self.assertNotIn("review me", repr(record))

    def test_failed_dispatch_is_marked_unknown_and_never_reclaimed(self):
        class FailingHandler:
            def __call__(self, raw):
                raise TimeoutError("remote outcome ambiguous")

        runtime = GuardedToolRuntime({"echo": FailingHandler()}, AllowEcho())
        protocol = StructuredToolProtocol(runtime)
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=protocol, audit_log=self.audit,
            execution_ledger=self.ledger,
        )
        pending = service.request((self.call,), actor="owner-1", session_id="conversation-1")[0]
        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        pending_hash = __import__("hashlib").sha256(pending.pending_id.encode()).hexdigest()
        execution_id = __import__("hashlib").sha256(
            ("yuki-approved-execution:v1:" + pending_hash).encode()
        ).hexdigest()
        self.assertEqual(outcome.status, "recovery_required")
        self.assertEqual(self.ledger.get(execution_id, "call_1")["state"], "unknown")
        self.assertIsNone(self.ledger.claim(execution_id, "call_1"))

    def test_sqlite_audit_accepts_complete_approval_lifecycle(self):
        audit_path = str(Path(self.tmp.name) / "lifecycle-audit.sqlite3")
        durable_audit = SQLiteApprovalAuditLog(audit_path)
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol, audit_log=durable_audit
        )
        pending = service.request(
            (self.call,), actor="owner-1", session_id="conversation-1"
        )[0]
        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(outcome.status, "completed")
        self.assertTrue(durable_audit.verify_chain())
        self.assertEqual(
            [event["event_type"] for event in reversed(durable_audit.list_events())],
            ["requested", "approved", "execution_started", "executed"],
        )

    def test_sqlite_audit_persists_ambiguous_dispatch_outcome(self):
        class RaisingProtocol:
            def dispatch(self, envelope, *, execution_id=None):
                raise TimeoutError("remote outcome unknown")

        audit_path = str(Path(self.tmp.name) / "ambiguous-audit.sqlite3")
        durable_audit = SQLiteApprovalAuditLog(audit_path)
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=RaisingProtocol(), audit_log=durable_audit
        )
        pending = service.request(
            (self.call,), actor="owner-1", session_id="conversation-1"
        )[0]
        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        self.assertEqual(outcome.status, "recovery_required")
        self.assertTrue(durable_audit.verify_chain())
        self.assertEqual(
            [event["event_type"] for event in reversed(durable_audit.list_events())],
            ["requested", "approved", "execution_started", "outcome_unknown"],
        )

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


    def test_ledger_completion_failure_after_handler_side_effect_requires_reconciliation(self):
        from core.approval_recovery import ApprovalRecoveryScanner

        audit = SQLiteApprovalAuditLog(str(Path(self.tmp.name) / "completion-failure-audit.sqlite3"))
        ledger = SQLiteToolExecutionLedger(str(Path(self.tmp.name) / "completion-failure-ledger.sqlite3"))
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol,
            audit_log=audit, execution_ledger=ledger,
        )
        pending = service.request(
            (self.call,), actor="owner-1", session_id="conversation-1"
        )[0]
        original_complete = ledger.complete

        def fail_complete(*args, **kwargs):
            raise OSError("simulated durable completion write failure")

        ledger.complete = fail_complete
        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )

        pending_hash = __import__("hashlib").sha256(
            pending.pending_id.encode()
        ).hexdigest()
        execution_id = __import__("hashlib").sha256(
            ("yuki-approved-execution:v1:" + pending_hash).encode()
        ).hexdigest()
        record = ledger.get(execution_id, "call_1")
        candidate = ApprovalRecoveryScanner(audit, ledger).scan()[0]

        self.assertEqual(outcome.status, "recovery_required")
        self.assertEqual(outcome.result, {"error_type": "OSError"})
        self.assertEqual(len(self.invocations), 1)
        self.assertEqual(record["state"], "started")
        self.assertEqual(candidate.ledger_status, "started")
        self.assertEqual(candidate.ledger_records[0]["state"], "started")
        self.assertEqual(candidate.status, "outcome_unknown")
        self.assertIsNone(ledger.claim(execution_id, "call_1"))
        self.assertTrue(audit.verify_chain())


    def test_ledger_start_failure_after_claim_blocks_handler_and_requires_reconciliation(self):
        from core.approval_recovery import ApprovalRecoveryScanner

        audit = SQLiteApprovalAuditLog(str(Path(self.tmp.name) / "start-failure-audit.sqlite3"))
        ledger = SQLiteToolExecutionLedger(str(Path(self.tmp.name) / "start-failure-ledger.sqlite3"))
        service = StructuredToolApprovalService(
            pending_store=self.store, tool_protocol=self.protocol,
            audit_log=audit, execution_ledger=ledger,
        )
        pending = service.request(
            (self.call,), actor="owner-1", session_id="conversation-1"
        )[0]
        ledger.mark_started = lambda *args, **kwargs: None

        outcome = service.approve(
            pending.pending_id, actor="owner-1", session_id="conversation-1",
            confirm=lambda action: True,
        )
        pending_hash = __import__("hashlib").sha256(
            pending.pending_id.encode()
        ).hexdigest()
        execution_id = __import__("hashlib").sha256(
            ("yuki-approved-execution:v1:" + pending_hash).encode()
        ).hexdigest()
        record = ledger.get(execution_id, "call_1")
        candidate = ApprovalRecoveryScanner(audit, ledger).scan()[0]

        self.assertEqual(outcome.status, "recovery_required")
        self.assertEqual(len(self.invocations), 0)
        self.assertEqual(record["state"], "claimed")
        self.assertEqual(candidate.ledger_status, "claimed")
        self.assertEqual(candidate.status, "outcome_unknown")
        self.assertIsNone(ledger.claim(execution_id, "call_1"))
        self.assertTrue(audit.verify_chain())


if __name__ == "__main__":
    unittest.main()
