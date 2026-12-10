"""Fail-closed bridge from durable task approvals to guarded tool execution.

This adapter does not grant permissions. It consumes one owner-approved task
snapshot, derives trusted handler capabilities from StructuredToolProtocol,
and delegates execution to that protocol with the shared durable ledger.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from core.structured_tool_protocol import StructuredToolProtocol
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class TaskToolApprovalDispatchError(RuntimeError):
    """Raised when a task approval cannot safely be dispatched."""


class TaskToolApprovalDispatcher:
    """Dispatch exactly one claimed task action through Yuki's guarded boundary."""

    def __init__(
        self,
        *,
        task_store: TaskStore,
        tool_protocol: StructuredToolProtocol,
        execution_ledger: SQLiteToolExecutionLedger,
        audit: Callable[..., Any],
    ) -> None:
        if not isinstance(task_store, TaskStore):
            raise TypeError("task_store must be a TaskStore")
        if not isinstance(tool_protocol, StructuredToolProtocol):
            raise TypeError("tool_protocol must be a StructuredToolProtocol")
        if not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError("execution_ledger must be a SQLiteToolExecutionLedger")
        if not callable(audit):
            raise TypeError("a task-scoped durable audit callback is required")
        self._tasks = task_store
        self._protocol = tool_protocol
        self._ledger = execution_ledger
        self._audit = audit

    def dispatch_claimed_action(
        self, task_id: str, worker_id: str, *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Consume one approved action, honoring cancellation before side effects."""
        if cancel_check is not None and not callable(cancel_check):
            raise TypeError("cancel_check must be callable")
        if cancel_check is not None and cancel_check():
            return {"status": "cancelled"}
        claimed = self._tasks.get_approved_tool_action(task_id, worker_id)
        if claimed is None:
            return {"status": "no_claimable_action"}
        action = claimed.get("action")
        execution_id = claimed.get("execution_id")
        digest = claimed.get("action_digest")
        if (
            not isinstance(action, dict)
            or set(action) != {"kind", "tool_name", "call_id", "arguments"}
            or action.get("kind") != "structured_tool_call"
            or not isinstance(action.get("tool_name"), str)
            or not isinstance(action.get("call_id"), str)
            or not isinstance(action.get("arguments"), dict)
            or not isinstance(execution_id, str)
            or len(execution_id) != 64
            or not isinstance(digest, str)
            or len(digest) != 64
        ):
            raise TaskToolApprovalDispatchError("claimed task action is malformed")

        if cancel_check is not None and cancel_check():
            return {"status": "cancelled"}
        tool_name = action["tool_name"]
        call_id = action["call_id"]
        arguments = action["arguments"]
        # Unknown tools are rejected before ledger creation or any handler call.
        # Idempotency capability is read only from the trusted handler registry.
        if not self._protocol.has_registered_tool(tool_name):
            raise TaskToolApprovalDispatchError("approved tool is not registered")
        supports_idempotency = self._protocol.tool_supports_idempotency(tool_name)
        envelope = json.dumps(
            {"tool_calls": [{"id": call_id, "name": tool_name, "arguments": arguments}]},
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )

        # The protocol emits the audit anchor only after its durable ledger
        # transition to started and immediately before invoking the handler.
        record = self._ledger.prepare(
            execution_id,
            call_id,
            tool_name,
            arguments,
            idempotency_supported=supports_idempotency,
        )
        if record["state"] != "prepared":
            raise TaskToolApprovalDispatchError(
                "execution already claimed or has an ambiguous outcome; recovery is required"
            )
        # StructuredToolProtocol owns the single claim -> started transition.
        # Claiming here as well would make the protocol reject its own second claim.

        def on_call_started(_call):
            self._audit(
                event="task_tool_execution_started",
                task_id=task_id,
                worker_id=worker_id,
                execution_id=execution_id,
                action_digest=digest,
                tool_name=tool_name,
            )
            # The ledger is already durably marked started at this boundary.
            # Raising here makes the protocol mark the outcome unknown without
            # invoking the handler; recovery must explicitly resolve the record.
            if cancel_check is not None and cancel_check():
                raise TaskToolApprovalDispatchError(
                    "cancellation arrived after durable start; recovery is required"
                )

        try:
            results = self._protocol.dispatch(
                envelope,
                execution_id=execution_id,
                execution_ledger=self._ledger,
                on_call_started=on_call_started,
            )
        except Exception as exc:
            # StructuredToolProtocol marks a started ledger row unknown when
            # invocation raises. Keep the audit record deliberately opaque.
            try:
                self._audit(
                    event="task_tool_execution_unknown",
                    task_id=task_id,
                    worker_id=worker_id,
                    execution_id=execution_id,
                    action_digest=digest,
                    tool_name=tool_name,
                    error_type=type(exc).__name__,
                )
            except Exception as audit_exc:
                raise TaskToolApprovalDispatchError(
                    "tool outcome and audit persistence are ambiguous; recovery is required"
                ) from audit_exc
            if (
                isinstance(exc, TaskToolApprovalDispatchError)
                and "cancellation arrived after durable start" in str(exc)
            ):
                return {
                    "status": "recovery_required",
                    "execution_id": execution_id,
                    "reason": "cancelled_after_tool_start",
                }
            raise TaskToolApprovalDispatchError(
                "tool outcome is ambiguous; operator recovery is required"
            ) from exc

        if len(results) != 1 or results[0].status not in {"completed", "completed_output_truncated"}:
            self._audit(
                event="task_tool_execution_unknown",
                task_id=task_id,
                worker_id=worker_id,
                execution_id=execution_id,
                action_digest=digest,
                tool_name=tool_name,
                dispatch_status=(results[0].status if results else "empty"),
            )
            return {"status": "recovery_required", "execution_id": execution_id}

        # Completion is accepted only after the protocol has durably completed
        # the exact ledger entry. TaskStore independently verifies its digest.
        self._audit(
            event="task_tool_execution_completed",
            task_id=task_id,
            worker_id=worker_id,
            execution_id=execution_id,
            action_digest=digest,
            tool_name=tool_name,
        )
        completed = self._tasks.mark_approved_tool_action_completed(
            task_id, worker_id, self._ledger
        )
        return {
            "status": "completed",
            "execution_id": execution_id,
            "action_digest": digest,
            "task_confirmation": completed["status"],
        }
