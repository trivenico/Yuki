import tempfile
import unittest
from pathlib import Path

from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.task_tool_approval_dispatcher import (
    TaskToolApprovalDispatcher,
    TaskToolApprovalDispatchError,
)
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class _AllowPolicy:
    def authorize_tool(self, name):
        return True


class TaskToolApprovalDispatcherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.tasks = TaskStore(root / "tasks.sqlite3")
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite3"))
        self.calls = []
        self.audit_events = []
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or "ok"},
            _AllowPolicy(),
        )
        self.protocol = StructuredToolProtocol(runtime)
        self.dispatcher = TaskToolApprovalDispatcher(
            task_store=self.tasks,
            tool_protocol=self.protocol,
            execution_ledger=self.ledger,
            audit=lambda **event: self.audit_events.append(event),
        )

    def tearDown(self):
        self.temp.cleanup()

    def _approved_task(self, tool_name="echo"):
        owner, session, worker = "owner-1", "session-1", "worker-1"
        task = self.tasks.submit(
            "registered-handler-task", {"operation": "run"},
            approval_required=False, owner_id=owner, session_id=session,
        )
        self.assertIsNotNone(self.tasks.claim_next(worker))
        action = {
            "kind": "structured_tool_call",
            "tool_name": tool_name,
            "call_id": "call-1",
            "arguments": {"value": "safe"},
        }
        pending = self.tasks.request_tool_approval(
            task["id"], worker, action, owner_id=owner, session_id=session,
        )
        self.tasks.approve_tool_action(
            task["id"], owner_id=owner, session_id=session,
            action_digest=pending["action_digest"], approved_by=owner,
        )
        self.assertIsNotNone(self.tasks.claim_next(worker))
        return task["id"], worker

    def test_dispatches_through_guarded_protocol_and_confirms_ledger(self):
        task_id, worker = self._approved_task()
        result = self.dispatcher.dispatch_claimed_action(task_id, worker)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.calls, ['{"value":"safe"}'])
        record = self.ledger.get(result["execution_id"], "call-1")
        self.assertEqual(record["state"], "completed")
        self.assertFalse(record["idempotency_supported"])
        self.assertEqual(self.audit_events[0]["event"], "task_tool_execution_started")
        self.assertEqual(self.audit_events[-1]["event"], "task_tool_execution_completed")
        self.assertNotIn("arguments", self.audit_events[0])
        self.assertNotIn("result", self.audit_events[0])

    def test_started_audit_is_written_after_durable_ledger_start(self):
        task_id, worker = self._approved_task()
        observed_states = []

        def audit(**event):
            if event["event"] == "task_tool_execution_started":
                record = self.ledger.get(event["execution_id"], "call-1")
                observed_states.append(record["state"])
            self.audit_events.append(event)

        self.dispatcher = TaskToolApprovalDispatcher(
            task_store=self.tasks,
            tool_protocol=self.protocol,
            execution_ledger=self.ledger,
            audit=audit,
        )
        result = self.dispatcher.dispatch_claimed_action(task_id, worker)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(observed_states, ["started"])
        self.assertEqual(len(self.calls), 1)

    def test_unknown_tool_is_rejected_before_ledger_or_handler(self):
        task_id, worker = self._approved_task("not_registered")
        with self.assertRaisesRegex(TaskToolApprovalDispatchError, "not registered"):
            self.dispatcher.dispatch_claimed_action(task_id, worker)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.audit_events, [])

    def test_second_dispatch_cannot_replay_claimed_action(self):
        task_id, worker = self._approved_task()
        first = self.dispatcher.dispatch_claimed_action(task_id, worker)
        self.assertEqual(first["status"], "completed")
        second = self.dispatcher.dispatch_claimed_action(task_id, worker)
        self.assertEqual(second["status"], "no_claimable_action")
        self.assertEqual(len(self.calls), 1)


    def test_cancellation_before_claim_does_not_dispatch_or_prepare_ledger(self):
        task_id, worker = self._approved_task()
        result = self.dispatcher.dispatch_claimed_action(
            task_id, worker, cancel_check=lambda: True,
        )
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.ledger.list_recoverable(), [])

    def test_cancellation_after_durable_start_marks_unknown_without_handler(self):
        task_id, worker = self._approved_task()
        checks = iter((False, False, True))
        result = self.dispatcher.dispatch_claimed_action(
            task_id, worker, cancel_check=lambda: next(checks),
        )
        self.assertEqual(result["status"], "recovery_required")
        self.assertEqual(result["reason"], "cancelled_after_tool_start")
        self.assertEqual(self.calls, [])
        rows = self.ledger.list_recoverable()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "unknown")

    def test_started_audit_failure_marks_unknown_without_invoking_handler(self):
        task_id, worker = self._approved_task()
        events = []

        def audit(**event):
            events.append(event["event"])
            if event["event"] == "task_tool_execution_started":
                raise OSError("audit store unavailable")

        self.dispatcher = TaskToolApprovalDispatcher(
            task_store=self.tasks,
            tool_protocol=self.protocol,
            execution_ledger=self.ledger,
            audit=audit,
        )
        with self.assertRaisesRegex(TaskToolApprovalDispatchError, "ambiguous"):
            self.dispatcher.dispatch_claimed_action(task_id, worker)

        self.assertEqual(self.calls, [])
        self.assertEqual(events, [
            "task_tool_execution_started",
            "task_tool_execution_unknown",
        ])
        rows = self.ledger.list_recoverable()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "unknown")


    def test_truncated_durable_output_still_completes_approved_task(self):
        task_id, worker = self._approved_task()
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: "x" * 5_000},
            _AllowPolicy(),
        )
        self.protocol = StructuredToolProtocol(runtime)
        self.dispatcher = TaskToolApprovalDispatcher(
            task_store=self.tasks,
            tool_protocol=self.protocol,
            execution_ledger=self.ledger,
            audit=lambda **event: self.audit_events.append(event),
        )
        result = self.dispatcher.dispatch_claimed_action(task_id, worker)
        self.assertEqual(result["status"], "completed")
        record = self.ledger.get(result["execution_id"], "call-1")
        stored = self.ledger.get_result(result["execution_id"], "call-1")
        self.assertEqual(record["state"], "completed")
        self.assertEqual(stored["result_status"], "completed_output_truncated")
        self.assertLessEqual(len(stored["output"].encode("utf-8")), 3_600)


if __name__ == "__main__":
    unittest.main()
