"""Read-only discovery and explicit resolution for ambiguous task tool actions.

This service never dispatches or retries tools. Its resolve method must only be
exposed behind an authenticated operator/admin API boundary.
"""
from __future__ import annotations

from typing import Any

from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.tool_execution_ledger import ExecutionLedgerConflict, SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class TaskToolRecoveryError(RuntimeError):
    """Raised when a recovery decision cannot be safely recorded."""


class TaskToolRecoveryService:
    def __init__(self, *, task_store: TaskStore,
                 execution_ledger: SQLiteToolExecutionLedger,
                 audit_log: SQLiteTaskToolAuditLog):
        if not isinstance(task_store, TaskStore):
            raise TypeError("task_store must be a TaskStore")
        if not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError("execution_ledger must be a SQLiteToolExecutionLedger")
        if not isinstance(audit_log, SQLiteTaskToolAuditLog):
            raise TypeError("task_tool_audit_log_required")
        self._tasks = task_store
        self._ledger = execution_ledger
        self._audit = audit_log

    def scan(self, *, limit: int = 100) -> tuple[dict[str, Any], ...]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if not self._audit.verify_chain():
            raise TaskToolRecoveryError("task_tool_audit_integrity_check_failed")
        candidates = []
        for task in self._tasks.list_tasks(limit=1000):
            events = self._audit.list_events(task_id=task["id"], limit=1000)
            approval = self._tasks.tool_action_recovery_metadata(task["id"])
            if not events or (
                approval is not None and approval["claimed"]
                and not any(item["execution_id"] == approval["execution_id"] for item in events)
            ):
                # TaskStore and the audit journal commit independently. A worker
                # can crash after claiming an approved action but before writing
                # its first audit anchor; do not silently hide that side effect.
                if approval is not None and approval["claimed"]:
                    call_id = approval["call_id"]
                    if not self._ledger.verify_event_chain(approval["execution_id"]):
                        raise TaskToolRecoveryError("execution_ledger_integrity_check_failed")
                    record = self._ledger.get(approval["execution_id"], call_id)
                    if record is not None and not self._ledger.verify_call_history(
                        approval["execution_id"], call_id,
                    ):
                        raise TaskToolRecoveryError("execution_ledger_integrity_check_failed")
                    records = self._ledger.list_for_execution(approval["execution_id"])
                    if len(records) > 1:
                        ledger_state = "conflicting"
                    elif record is None:
                        ledger_state = "missing"
                    elif (record["tool_name"] != approval["tool_name"]
                          or record["payload_hash"] != approval["payload_hash"]):
                        ledger_state = "conflicting"
                    else:
                        ledger_state = record["state"]
                    candidates.append({
                        "task_id": task["id"], "task_status": task["status"],
                        "execution_id": approval["execution_id"],
                        "action_digest": approval["action_digest"],
                        "tool_name": approval["tool_name"], "call_id": call_id,
                        "ledger_state": ledger_state,
                        "last_event": "task_tool_execution_missing_audit",
                        "last_event_id": 0,
                    })
                    if len(candidates) >= limit:
                        return tuple(candidates)
                if not events:
                    continue
            by_execution: dict[str, list[dict[str, Any]]] = {}
            for event in events:
                by_execution.setdefault(event["execution_id"], []).append(event)
            for execution_id, lifecycle in by_execution.items():
                latest = lifecycle[0]  # list_events is newest-first
                if latest["event_type"] == "task_tool_recovery_resolved":
                    resolution = latest["metadata"].get("resolution")
                    if resolution == "not_executed":
                        approval = self._tasks.tool_action_recovery_metadata(task["id"])
                        call_id = approval.get("call_id") if isinstance(approval, dict) else None
                        if (
                            approval is None or not approval.get("claimed")
                            or approval.get("execution_id") != execution_id
                            or approval.get("action_digest") != latest["action_digest"]
                            or approval.get("tool_name") != latest["tool_name"]
                            or not isinstance(call_id, str) or not call_id
                        ):
                            raise TaskToolRecoveryError("recovery_audit_identity_mismatch")
                        if (
                            not self._ledger.verify_event_chain(execution_id)
                            or not self._ledger.verify_call_history(execution_id, call_id)
                        ):
                            raise TaskToolRecoveryError("execution_ledger_integrity_check_failed")
                        ledger_record = self._ledger.get(execution_id, call_id)
                        if (
                            not isinstance(ledger_record, dict)
                            or ledger_record.get("tool_name") != approval["tool_name"]
                            or ledger_record.get("payload_hash") != approval["payload_hash"]
                        ):
                            raise TaskToolRecoveryError("recovery_audit_identity_mismatch")
                        fence = self._ledger.get_recovery_fence(execution_id, call_id)
                        if fence is None:
                            raise TaskToolRecoveryError("recovery_audit_without_execution_fence")
                        if fence["audit_pending"]:
                            try:
                                self._ledger.mark_recovery_audited(
                                    execution_id, call_id, latest["event_id"],
                                )
                            except Exception as exc:
                                raise TaskToolRecoveryError(
                                    "recovery_audit_receipt_pending_reconciliation"
                                ) from exc
                            fence = self._ledger.get_recovery_fence(execution_id, call_id)
                        if (
                            fence is None or fence["audit_pending"]
                            or fence["audit_event_id"] != latest["event_id"]
                        ):
                            raise TaskToolRecoveryError("recovery_audit_receipt_mismatch")
                    if resolution != "unresolved":
                        continue
                elif latest["event_type"] not in {
                    "task_tool_execution_started",
                    "task_tool_execution_unknown",
                    "task_tool_execution_completed",
                }:
                    continue
                task_events = self._tasks.events(task["id"])
                if any(
                    item["event"] == "tool_action_execution_confirmed"
                    and item.get("details", {}).get("action_digest") == latest["action_digest"]
                    for item in task_events
                ):
                    continue
                approval = self._tasks.tool_action_recovery_metadata(task["id"])
                if (
                    approval is None
                    or not approval["claimed"]
                    or approval["completed"]
                    or approval["execution_id"] != execution_id
                    or approval["action_digest"] != latest["action_digest"]
                    or approval["tool_name"] != latest["tool_name"]
                ):
                    ledger_state, call_id = "conflicting", None
                else:
                    call_id = approval["call_id"]
                    if not self._ledger.verify_event_chain(execution_id):
                        raise TaskToolRecoveryError("execution_ledger_integrity_check_failed")
                    ledger_record = self._ledger.get(execution_id, call_id)
                    if ledger_record is not None and not self._ledger.verify_call_history(
                        execution_id, call_id,
                    ):
                        raise TaskToolRecoveryError("execution_ledger_integrity_check_failed")
                    all_records = self._ledger.list_for_execution(execution_id)
                    if len(all_records) > 1:
                        ledger_state = "conflicting"
                    elif ledger_record is None:
                        ledger_state = "missing"
                    elif (
                        ledger_record["tool_name"] != approval["tool_name"]
                        or ledger_record["payload_hash"] != approval["payload_hash"]
                    ):
                        ledger_state = "conflicting"
                    else:
                        ledger_state = ledger_record["state"]
                candidates.append({
                    "task_id": task["id"],
                    "task_status": task["status"],
                    "execution_id": execution_id,
                    "action_digest": latest["action_digest"],
                    "tool_name": latest["tool_name"],
                    "call_id": call_id,
                    "ledger_state": ledger_state,
                    "last_event": latest["event_type"],
                    "last_event_id": latest["event_id"],
                })
                if len(candidates) >= limit:
                    return tuple(candidates)
        return tuple(candidates)

    def resolve(self, candidate: dict[str, Any], *, operator_id: str,
                decision: str, reason: str) -> dict[str, Any]:
        """Record a constrained operator decision; this never changes or replays a task."""
        required = {
            "task_id", "task_status", "execution_id", "action_digest",
            "tool_name", "call_id", "ledger_state", "last_event", "last_event_id",
        }
        if not isinstance(candidate, dict) or set(candidate) != required:
            raise ValueError("invalid_task_tool_recovery_candidate")
        if (not isinstance(decision, str)
                or decision not in {"executed", "not_executed", "unresolved"}):
            raise ValueError("invalid_recovery_decision")
        if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 256:
            raise ValueError("invalid_operator_identity")
        if not isinstance(reason, str) or len(reason.strip()) < 12 or len(reason) > 2000:
            raise ValueError("recovery_reason_required")
        if not self._audit.verify_chain():
            raise TaskToolRecoveryError("task_tool_audit_integrity_check_failed")

        current = next((item for item in self.scan(limit=1000)
                        if item["task_id"] == candidate["task_id"]
                        and item["execution_id"] == candidate["execution_id"]), None)
        if current != candidate:
            raise TaskToolRecoveryError("recovery_candidate_stale")
        approval = self._tasks.tool_action_recovery_metadata(candidate["task_id"])
        if (
            approval is None
            or not approval["claimed"]
            or approval["execution_id"] != candidate["execution_id"]
            or approval["action_digest"] != candidate["action_digest"]
            or approval["tool_name"] != candidate["tool_name"]
            or approval["call_id"] != candidate["call_id"]
        ):
            raise TaskToolRecoveryError("approved_action_identity_changed")

        record = None
        if not self._ledger.verify_event_chain(candidate["execution_id"]):
            raise TaskToolRecoveryError("execution_ledger_integrity_check_failed")
        records = self._ledger.list_for_execution(candidate["execution_id"])
        if candidate["call_id"] is not None:
            record = self._ledger.get(candidate["execution_id"], candidate["call_id"])
            if record is not None and not self._ledger.verify_call_history(
                candidate["execution_id"], candidate["call_id"],
            ):
                raise TaskToolRecoveryError("execution_ledger_integrity_check_failed")
        if len(records) > 1:
            state = "conflicting"
        elif record is None:
            state = "missing"
        elif (
            record["tool_name"] != approval["tool_name"]
            or record["payload_hash"] != approval["payload_hash"]
        ):
            state = "conflicting"
        else:
            state = record["state"]
        if state != candidate["ledger_state"]:
            raise TaskToolRecoveryError("recovery_candidate_stale")
        # The ledger and audit journal are separate SQLite transactions.
        # A crash can therefore leave either side ahead of the other. Never
        # let one record override a contradictory terminal audit event.
        if decision == "executed" and state != "completed":
            raise TaskToolRecoveryError("ledger_does_not_confirm_execution")
        if decision == "executed":
            try:
                verified_result = self._ledger.get_result(
                    candidate["execution_id"], candidate["call_id"],
                )
            except ExecutionLedgerConflict as exc:
                raise TaskToolRecoveryError("ledger_result_not_verified") from exc
            if (
                not isinstance(verified_result, dict)
                or verified_result.get("tool_name") != candidate["tool_name"]
                or verified_result.get("payload_hash") != approval["payload_hash"]
            ):
                raise TaskToolRecoveryError("ledger_result_identity_mismatch")
        if decision == "not_executed" and state not in {"prepared", "claimed"}:
            raise TaskToolRecoveryError("ledger_cannot_prove_non_execution")
        if (
            decision == "not_executed"
            and candidate["last_event"] == "task_tool_execution_completed"
        ):
            raise TaskToolRecoveryError("audit_confirms_execution")
        if (
            decision == "executed"
            and candidate["last_event"] == "task_tool_execution_unknown"
            and state != "completed"
        ):
            raise TaskToolRecoveryError("audit_and_ledger_outcomes_conflict")
        if decision == "unresolved" and state == "completed":
            raise TaskToolRecoveryError("completed_execution_requires_executed_decision")

        if candidate["last_event_id"] == 0 and candidate["last_event"] != "task_tool_execution_missing_audit":
            raise TaskToolRecoveryError("invalid_missing_audit_candidate")
        if decision == "not_executed":
            try:
                fenced_record = self._ledger.fence_not_executed(
                    candidate["execution_id"], candidate["call_id"]
                )
            except ExecutionLedgerConflict as exc:
                raise TaskToolRecoveryError("ledger_cannot_prove_non_execution") from exc
            if fenced_record["state"] != state:
                raise TaskToolRecoveryError("recovery_candidate_stale")

        try:
            event_id = self._audit(
                event="task_tool_recovery_resolved",
                task_id=candidate["task_id"],
                worker_id=operator_id,
                execution_id=candidate["execution_id"],
                action_digest=candidate["action_digest"],
                tool_name=candidate["tool_name"],
                resolution=decision,
                reason=reason,
                expected_last_event_id=candidate["last_event_id"],
            )
        except Exception as exc:
            if decision == "not_executed":
                raise TaskToolRecoveryError(
                    "execution_fenced_but_audit_incomplete"
                ) from exc
            raise TaskToolRecoveryError("recovery_audit_write_failed") from exc
        if decision == "not_executed":
            try:
                self._ledger.mark_recovery_audited(
                    candidate["execution_id"], candidate["call_id"], event_id,
                )
            except Exception as exc:
                raise TaskToolRecoveryError(
                    "recovery_audit_receipt_pending_reconciliation"
                ) from exc
        try:
            if not self._audit.verify_chain():
                raise TaskToolRecoveryError("recovery_audit_commit_verification_failed")
            committed = next((
                item for item in self._audit.list_events(
                    task_id=candidate["task_id"], limit=1000,
                ) if item["event_id"] == event_id
            ), None)
        except Exception as exc:
            if isinstance(exc, TaskToolRecoveryError):
                raise
            raise TaskToolRecoveryError("recovery_audit_commit_verification_failed") from exc
        if (
            not isinstance(committed, dict)
            or committed.get("execution_id") != candidate["execution_id"]
            or committed.get("action_digest") != candidate["action_digest"]
            or committed.get("tool_name") != candidate["tool_name"]
            or committed.get("event_type") != "task_tool_recovery_resolved"
            or committed.get("worker_id_hash") != self._audit._digest(operator_id)
            or committed.get("metadata", {}).get("resolution") != decision
            or committed.get("metadata", {}).get("reason_hash") != self._audit._digest(reason.strip())
        ):
            raise TaskToolRecoveryError("recovery_audit_commit_mismatch")
        if (record is not None and candidate["call_id"] is not None
                and not self._ledger.verify_call_history(
                    candidate["execution_id"], candidate["call_id"],
                )):
            raise TaskToolRecoveryError("execution_ledger_commit_verification_failed")
        if decision == "not_executed":
            fence = self._ledger.get_recovery_fence(
                candidate["execution_id"], candidate["call_id"],
            )
            if (
                not isinstance(fence, dict) or fence.get("audit_pending") is not False
                or fence.get("audit_event_id") != event_id
            ):
                raise TaskToolRecoveryError("recovery_audit_receipt_mismatch")
        return {
            "status": "recorded",
            "event_id": event_id,
            "decision": decision,
            "task_id": candidate["task_id"],
            "execution_id": candidate["execution_id"],
            "ledger_state": state,
            "replay_performed": False,
        }
