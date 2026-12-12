import tempfile
import unittest
from pathlib import Path

from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.task_tool_recovery import TaskToolRecoveryError, TaskToolRecoveryService
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class TaskToolRecoveryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.tasks = TaskStore(root / "tasks.sqlite3")
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite3"))
        self.audit = SQLiteTaskToolAuditLog(str(root / "audit.sqlite3"))
        self.service = TaskToolRecoveryService(
            task_store=self.tasks, execution_ledger=self.ledger,
            audit_log=self.audit,
        )
        self.task = self.tasks.submit(
            "handler", {"safe": True}, approval_required=False,
            owner_id="owner", session_id="session",
        )
        self.execution_id = None
        self.digest = None
        self.call_id = "call-1"
        self.args = {"value": "x"}

    def tearDown(self):
        self.temp.cleanup()

    def _record(self, state, *, write_audit=True, confirm_task=False):
        self.tasks.claim_next("worker")
        action = {
            "kind": "structured_tool_call", "tool_name": "safe.read",
            "call_id": self.call_id, "arguments": self.args,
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
        self.digest = claimed["action_digest"]
        self.ledger.prepare(self.execution_id, self.call_id, "safe.read", self.args)
        if state in {"claimed", "started", "unknown", "completed"}:
            self.ledger.claim(self.execution_id, self.call_id)
        if state in {"started", "unknown", "completed"}:
            self.ledger.mark_started(self.execution_id, self.call_id)
        if state == "unknown":
            self.ledger.mark_unknown(self.execution_id, self.call_id)
        if state == "completed":
            self.ledger.complete(self.execution_id, self.call_id, "safe output")
        if confirm_task:
            self.tasks.mark_approved_tool_action_completed(
                self.task["id"], "worker", self.ledger,
            )
        if write_audit:
            self.audit(
                event="task_tool_execution_started", task_id=self.task["id"],
                worker_id="worker", execution_id=self.execution_id,
                action_digest=self.digest, tool_name="safe.read",
            )

    def test_scan_is_metadata_only_and_executed_decision_requires_completed_ledger(self):
        self._record("completed")
        candidates = self.service.scan()
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["ledger_state"], "completed")
        result = self.service.resolve(
            candidate, operator_id="admin-1", decision="executed",
            reason="Ledger confirms the exact execution completed.",
        )
        self.assertEqual(result["status"], "recorded")
        self.assertFalse(result["replay_performed"])
        self.assertEqual(self.service.scan(), ())
        audit_events = self.audit.list_events(task_id=self.task["id"])
        self.assertEqual(audit_events[0]["event_type"], "task_tool_recovery_resolved")
        self.assertNotIn("reason", audit_events[0]["metadata"])
        self.assertIn("reason_hash", audit_events[0]["metadata"])
        self.assertTrue(self.audit.verify_chain())

    def test_resolution_rejects_conflicting_execution_ledger_records(self):
        self._record("completed")
        self.ledger.prepare(
            self.execution_id, "unexpected-call", "safe.read",
            {"value": "different"},
        )
        candidate = self.service.scan()[0]
        self.assertEqual(candidate["ledger_state"], "conflicting")
        with self.assertRaisesRegex(
            TaskToolRecoveryError, "ledger_does_not_confirm_execution"
        ):
            self.service.resolve(
                candidate, operator_id="admin-1", decision="executed",
                reason="Conflicting ledger records prevent exact attribution.",
            )

    def test_claimed_action_without_any_audit_anchor_is_visible(self):
        self._record("claimed", write_audit=False)
        candidates = self.service.scan()
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["last_event"], "task_tool_execution_missing_audit")
        self.assertEqual(candidates[0]["last_event_id"], 0)
        self.assertEqual(candidates[0]["ledger_state"], "claimed")
        result = self.service.resolve(
            candidates[0], operator_id="admin-1", decision="not_executed",
            reason="Ledger proves the action was never started.",
        )
        self.assertEqual(result["decision"], "not_executed")
        self.assertIsNone(
            self.ledger.mark_started(self.execution_id, self.call_id)
        )
        self.assertEqual(
            self.ledger.get(self.execution_id, self.call_id)["state"], "claimed"
        )
        self.assertTrue(self.audit.verify_chain())

    def test_completed_action_without_audit_anchor_is_visible(self):
        self._record("completed", write_audit=False, confirm_task=True)
        candidates = self.service.scan()
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["last_event"], "task_tool_execution_missing_audit")
        self.assertEqual(candidates[0]["ledger_state"], "completed")
        with self.assertRaises(TaskToolRecoveryError):
            self.service.resolve(
                candidates[0], operator_id="admin-1", decision="not_executed",
                reason="A completed ledger cannot support non-execution.",
            )
        result = self.service.resolve(
            candidates[0], operator_id="admin-1", decision="executed",
            reason="TaskStore and ledger confirm exact action completion.",
        )
        self.assertEqual(result["decision"], "executed")
        self.assertTrue(self.audit.verify_chain())

    def test_not_executed_only_when_ledger_never_started(self):
        self._record("claimed")
        candidate = self.service.scan()[0]
        result = self.service.resolve(
            candidate, operator_id="admin-1", decision="not_executed",
            reason="Ledger remained claimed and never started.",
        )
        self.assertEqual(result["ledger_state"], "claimed")

    def test_not_executed_resolution_commits_matching_ledger_audit_receipt(self):
        self._record("claimed")
        candidate = self.service.scan()[0]
        result = self.service.resolve(
            candidate, operator_id="admin-1", decision="not_executed",
            reason="Ledger remained claimed and never started.",
        )
        fence = self.ledger.get_recovery_fence(self.execution_id, self.call_id)
        self.assertFalse(fence["audit_pending"])
        self.assertEqual(fence["audit_event_id"], result["event_id"])
        self.assertTrue(self.ledger.verify_call_history(self.execution_id, self.call_id))

    def test_scan_reconciles_audit_commit_when_ledger_receipt_write_fails(self):
        self._record("claimed")
        candidate = self.service.scan()[0]
        original = self.ledger.mark_recovery_audited
        calls = {"count": 0}

        def fail_once(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("simulated ledger receipt outage")
            return original(*args, **kwargs)

        self.ledger.mark_recovery_audited = fail_once
        with self.assertRaisesRegex(
            TaskToolRecoveryError, "recovery_audit_receipt_pending_reconciliation"
        ):
            self.service.resolve(
                candidate, operator_id="admin-1", decision="not_executed",
                reason="Ledger remained claimed and never started.",
            )
        pending = self.ledger.get_recovery_fence(self.execution_id, self.call_id)
        self.assertTrue(pending["audit_pending"])
        self.assertEqual(self.service.scan(), ())
        committed = self.ledger.get_recovery_fence(self.execution_id, self.call_id)
        self.assertFalse(committed["audit_pending"])
        self.assertGreater(committed["audit_event_id"], 0)
        self.assertTrue(self.ledger.verify_call_history(self.execution_id, self.call_id))

    def test_scan_fails_closed_when_execution_ledger_history_is_tampered(self):
        self._record("claimed")
        with self.ledger._connect() as db:
            db.execute(
                "UPDATE tool_execution_events SET tool_name='unsafe.changed' "
                "WHERE execution_id=? AND call_id=?",
                (self.execution_id, self.call_id),
            )
        with self.assertRaisesRegex(
            TaskToolRecoveryError, "execution_ledger_integrity_check_failed"
        ):
            self.service.scan()

    def test_resolve_rejects_non_string_decision_values(self):
        self._record("claimed")
        candidate = self.service.scan()[0]
        for decision in (None, [], {}, 1):
            with self.subTest(decision=decision):
                with self.assertRaisesRegex(ValueError, "invalid_recovery_decision"):
                    self.service.resolve(
                        candidate, operator_id="admin-1", decision=decision,
                        reason="The decision type must be validated safely.",
                    )

    def test_completed_audit_event_blocks_not_executed_when_ledger_disagrees(self):
        self._record("claimed")
        self.audit(
            event="task_tool_execution_completed", task_id=self.task["id"],
            worker_id="worker", execution_id=self.execution_id,
            action_digest=self.digest, tool_name="safe.read",
        )
        candidate = self.service.scan()[0]
        self.assertEqual(candidate["ledger_state"], "claimed")
        with self.assertRaisesRegex(TaskToolRecoveryError, "audit_confirms_execution"):
            self.service.resolve(
                candidate, operator_id="admin-1", decision="not_executed",
                reason="Ledger and audit journal disagree on the outcome.",
            )

    def test_unknown_outcome_cannot_be_resolved_as_not_executed(self):
        self._record("unknown")
        candidate = self.service.scan()[0]
        with self.assertRaisesRegex(TaskToolRecoveryError, "ledger_cannot_prove_non_execution"):
            self.service.resolve(
                candidate, operator_id="admin-1", decision="not_executed",
                reason="Attempted resolution without sufficient evidence.",
            )

    def test_unresolved_decision_remains_visible_for_later_operator_review(self):
        self._record("unknown")
        candidate = self.service.scan()[0]
        result = self.service.resolve(
            candidate, operator_id="admin-1", decision="unresolved",
            reason="External outcome cannot yet be independently verified.",
        )
        self.assertEqual(result["decision"], "unresolved")
        refreshed = self.service.scan()
        self.assertEqual(len(refreshed), 1)
        self.assertEqual(refreshed[0]["last_event"], "task_tool_recovery_resolved")

    def test_stale_candidate_is_rejected_after_new_audit_event(self):
        self._record("completed")
        candidate = self.service.scan()[0]
        self.audit(
            event="task_tool_execution_unknown", task_id=self.task["id"],
            worker_id="worker", execution_id=self.execution_id,
            action_digest=self.digest, tool_name="safe.read",
        )
        with self.assertRaisesRegex(TaskToolRecoveryError, "stale"):
            self.service.resolve(
                candidate, operator_id="admin-1", decision="executed",
                reason="Candidate changed since it was inspected.",
            )


if __name__ == "__main__":
    unittest.main()
