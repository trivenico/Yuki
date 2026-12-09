"""Execution-bound, durable approvals for exact structured tool calls.

This service creates reviewable snapshots and consumes each approval exactly once
before dispatching the same tool name and arguments through StructuredToolProtocol.
GuardedToolRuntime authorization remains mandatory at dispatch time.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
from typing import Any, Callable

from core.pending_approvals import SQLitePendingApprovalStore
from core.structured_tool_protocol import StructuredToolCall, StructuredToolProtocol
from core.tool_execution_ledger import SQLiteToolExecutionLedger


@dataclass(frozen=True)
class StructuredApprovalOutcome:
    ok: bool
    status: str
    pending_id: str | None = None
    result: Any = None


class StructuredToolApprovalService:
    def __init__(self, *, pending_store, tool_protocol: StructuredToolProtocol, audit_log=None, execution_ledger=None):
        if not isinstance(pending_store, SQLitePendingApprovalStore):
            raise TypeError("pending_store must be a durable SQLitePendingApprovalStore.")
        if not isinstance(tool_protocol, StructuredToolProtocol):
            raise TypeError("tool_protocol must be a StructuredToolProtocol.")
        if audit_log is None or not callable(getattr(audit_log, "append", None)):
            raise TypeError("a durable audit_log with append() is required.")
        self.pending_store = pending_store
        self.tool_protocol = tool_protocol
        if execution_ledger is not None and not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError("execution_ledger must be a durable SQLiteToolExecutionLedger.")
        self.audit_log = audit_log
        self.execution_ledger = execution_ledger

    @staticmethod
    def _identity(actor: str, session_id: str) -> None:
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 256:
            raise ValueError("A bounded authenticated actor is required.")
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 256:
            raise ValueError("A bounded conversation/session identity is required.")

    def request(self, calls, *, actor: str, session_id: str) -> tuple[StructuredApprovalOutcome, ...]:
        self._identity(actor, session_id)
        if (not isinstance(calls, tuple) or not 1 <= len(calls) <= 5
                or any(not isinstance(call, StructuredToolCall) for call in calls)):
            raise ValueError("calls must be a tuple containing one to five validated tool calls.")
        pending = []
        try:
            for call in calls:
                action = {
                    "kind": "structured_tool_call",
                    "tool_name": call.name,
                    "call_id": call.call_id,
                    "arguments": dict(call.arguments),
                }
                stored = self.pending_store.put(
                    call.name, dict(call.arguments), action, actor=actor, session_id=session_id
                )
                pending.append(StructuredApprovalOutcome(
                    False, "pending_approval", pending_id=stored.pending_id, result=action
                ))
                self._audit("requested", stored.pending_id, actor, call.name)
        except Exception:
            # Do not leave a partially recorded batch available after audit/storage failure.
            for item in pending:
                try:
                    self.pending_store.deny(item.pending_id)
                except Exception:
                    pass
            raise
        return tuple(pending)

    def approve(self, pending_id: str, *, actor: str, session_id: str,
                confirm: Callable[[dict[str, Any]], bool]) -> StructuredApprovalOutcome:
        self._identity(actor, session_id)
        if not callable(confirm):
            raise TypeError("confirm must be callable.")
        preview = self.pending_store.get(pending_id)
        if preview is None:
            return StructuredApprovalOutcome(False, "pending_not_found", pending_id=pending_id)
        actor_hash = hashlib.sha256(actor.encode("utf-8")).hexdigest()
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        if (not hmac.compare_digest(preview.actor_hash, actor_hash)
                or not hmac.compare_digest(preview.session_hash, session_hash)):
            return StructuredApprovalOutcome(False, "pending_not_found", pending_id=pending_id)
        display = json.loads(json.dumps(preview.action, ensure_ascii=False))
        try:
            confirmed = confirm(display) is True
        except Exception:
            confirmed = False

        # Consume even an explicit denial. The user must request a fresh approval
        # rather than being able to replay a previously reviewed proposal.
        claimed = self.pending_store.consume(pending_id, actor=actor, session_id=session_id)
        if claimed is None:
            return StructuredApprovalOutcome(False, "pending_not_found", pending_id=pending_id)
        # The user confirmed the preview read before the atomic claim. Re-check
        # that the exact reviewed snapshot is the one actually claimed; this
        # closes a read/confirm/consume time-of-check-to-time-of-use gap.
        if (claimed.skill_id != preview.skill_id
                or claimed.arguments != preview.arguments
                or claimed.action != preview.action
                or claimed.action_digest != preview.action_digest):
            self._audit("invalid_snapshot", pending_id, actor, claimed.skill_id)
            return StructuredApprovalOutcome(False, "invalid_approval_snapshot", pending_id=pending_id)
        if not confirmed:
            self._audit("denied", pending_id, actor, claimed.skill_id)
            return StructuredApprovalOutcome(False, "approval_denied", pending_id=pending_id)

        action = claimed.action
        if (set(action) != {"kind", "tool_name", "call_id", "arguments"}
                or action.get("kind") != "structured_tool_call"
                or action.get("tool_name") != claimed.skill_id
                or action.get("arguments") != claimed.arguments
                or not isinstance(action.get("call_id"), str)):
            self._audit("invalid_snapshot", pending_id, actor, claimed.skill_id)
            return StructuredApprovalOutcome(False, "invalid_approval_snapshot", pending_id=pending_id)

        # Derive a stable opaque execution identity from the pending-token hash.
        # Recovery can recompute it from the audit candidate without exposing
        # or storing the original bearer token.
        pending_hash = hashlib.sha256(pending_id.encode("utf-8")).hexdigest()
        execution_id = hashlib.sha256(
            ("yuki-approved-execution:v1:" + pending_hash).encode("utf-8")
        ).hexdigest()
        # Persist the exact call before the audit start marker; claim only after
        # that marker so every non-prepared state has a visible recovery anchor.
        # Capability is read from the trusted handler registry, never caller input.
        if self.execution_ledger is not None:
            supports_idempotency = self.tool_protocol.tool_supports_idempotency(
                action["tool_name"]
            )
            self.execution_ledger.prepare(
                execution_id, action["call_id"], action["tool_name"],
                action["arguments"], idempotency_supported=supports_idempotency,
            )
        self._audit("approved", pending_id, actor, claimed.skill_id)
        # Persist the recovery anchor before claiming the execution. A crash
        # after this event but before claim is visible as prepared/not dispatched.
        self._audit("execution_started", pending_id, actor, claimed.skill_id)
        if self.execution_ledger is not None:
            if self.execution_ledger.claim(execution_id, action["call_id"]) is None:
                return StructuredApprovalOutcome(
                    False, "recovery_required", pending_id=pending_id,
                    result={"execution_ledger": "claim_unavailable"},
                )
        # The protocol advances claimed -> started immediately before invocation.
        envelope = json.dumps({"tool_calls": [{
            "id": action["call_id"], "name": action["tool_name"],
            "arguments": action["arguments"],
        }]}, ensure_ascii=False, separators=(",", ":"))
        try:
            if self.execution_ledger is None:
                result = self.tool_protocol.dispatch(envelope, execution_id=execution_id)
            else:
                result = self.tool_protocol.dispatch(
                    envelope, execution_id=execution_id,
                    execution_ledger=self.execution_ledger,
                )
        except Exception as exc:
            try:
                self._audit("outcome_unknown", pending_id, actor, claimed.skill_id)
            except Exception:
                pass
            # A raised dispatch may follow a partial external side effect. Do not
            # label it safely retryable; reconciliation or operator review is required.
            return StructuredApprovalOutcome(
                False, "recovery_required", pending_id=pending_id,
                result={"error_type": type(exc).__name__},
            )
        if any(getattr(item, "status", "completed") != "completed" for item in result):
            # A guarded dispatch can return a policy denial, missing tool, or
            # handler failure as a bounded string. Never mislabel those outcomes
            # as successful execution. A handler failure may follow a partial
            # external side effect, so retain the conservative unknown state.
            try:
                self._audit("outcome_unknown", pending_id, actor, claimed.skill_id)
            except Exception:
                pass
            return StructuredApprovalOutcome(
                False, "recovery_required", pending_id=pending_id,
                result={"dispatch_statuses": [
                    getattr(item, "status", "unknown") for item in result
                ]},
            )
        try:
            self._audit("executed", pending_id, actor, claimed.skill_id)
        except Exception:
            return StructuredApprovalOutcome(
                False, "recovery_required", pending_id=pending_id,
                result={"audit": "unavailable"},
            )
        return StructuredApprovalOutcome(True, "completed", pending_id=pending_id, result=result)

    def _audit(self, event_type: str, pending_id: str, actor: str, tool_name: str) -> None:
        if self.audit_log is not None:
            self.audit_log.append(
                event_type=event_type, pending_id=pending_id,
                actor=actor, skill_id=tool_name,
            )
