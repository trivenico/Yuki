"""Fail-closed discovery of approval executions requiring reconciliation."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Any

from core.approval_audit import SQLiteApprovalAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from automation.workflow_approval import AuthenticatedPrincipal


@dataclass(frozen=True)
class ApprovalRecoveryCandidate:
    """Opaque metadata for an execution that must not be automatically replayed."""

    pending_id_hash: str
    actor_hash: str
    skill_id: str
    started_event_id: int
    started_at: str
    status: str
    ledger_status: str = "not_configured"
    ledger_records: tuple[dict[str, Any], ...] = ()


class ApprovalRecoveryScanner:
    """Find interrupted or ambiguous executions after process restart."""

    RESOLVE_PERMISSION = "approval:recovery:resolve"

    def __init__(self, audit_log: SQLiteApprovalAuditLog, execution_ledger: SQLiteToolExecutionLedger | None = None, *, principal_resolver=None):
        if not isinstance(audit_log, SQLiteApprovalAuditLog):
            raise TypeError("trusted_sqlite_approval_audit_required")
        if execution_ledger is not None and not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError("execution_ledger_must_be_durable_sqlite")
        if principal_resolver is not None and not callable(principal_resolver):
            raise TypeError("principal_resolver_must_be_callable")
        self._audit_log = audit_log
        self._execution_ledger = execution_ledger
        self._principal_resolver = principal_resolver

    @property
    def audit_log(self):
        """Expose the exact audit authority used to derive recovery candidates."""
        return self._audit_log

    @property
    def execution_ledger(self) -> SQLiteToolExecutionLedger | None:
        return self._execution_ledger

    def attach_execution_ledger(self, ledger: SQLiteToolExecutionLedger) -> None:
        if not isinstance(ledger, SQLiteToolExecutionLedger):
            raise TypeError("execution_ledger_must_be_durable_sqlite")
        if self._execution_ledger not in (None, ledger):
            raise ValueError("recovery_scanner_already_uses_a_different_execution_ledger")
        self._execution_ledger = ledger

    def scan(self, *, limit: int = 1000) -> tuple[ApprovalRecoveryCandidate, ...]:
        # A broken audit chain invalidates recovery conclusions. Fail closed.
        if not self._audit_log.verify_chain():
            raise RuntimeError("approval_audit_integrity_check_failed")
        rows = self._audit_log.list_recovery_candidates(limit=limit)
        candidates = []
        for row in rows:
            ledger_status = "not_configured"
            ledger_records: tuple[dict[str, Any], ...] = ()
            if self._execution_ledger is not None:
                execution_id = hashlib.sha256(
                    ("yuki-approved-execution:v1:" + row["pending_id_hash"]).encode("utf-8")
                ).hexdigest()
                records = self._execution_ledger.list_for_execution(execution_id)
                ledger_records = tuple({
                    "call_id": item["call_id"],
                    "tool_name": item["tool_name"],
                    "state": item["state"],
                    "idempotency_supported": item["idempotency_supported"],
                } for item in records)
                states = {item["state"] for item in records}
                ledger_status = (
                    "missing" if not records else
                    next(iter(states)) if len(states) == 1 else "mixed"
                )
            candidates.append(ApprovalRecoveryCandidate(
                **row, ledger_status=ledger_status, ledger_records=ledger_records
            ))
        return tuple(candidates)

    def resolve(self, candidate: ApprovalRecoveryCandidate, *, request_context,
                decision: str, reason: str) -> int:
        """Record an admin-authorized decision; this never dispatches or retries."""
        if not isinstance(candidate, ApprovalRecoveryCandidate):
            raise TypeError("approval_recovery_candidate_required")
        if self._principal_resolver is None:
            raise PermissionError("Trusted recovery principal resolution is not configured.")
        try:
            principal = self._principal_resolver(request_context)
        except Exception as exc:
            raise PermissionError("Recovery authorization failed closed.") from exc
        if (
            not isinstance(principal, AuthenticatedPrincipal)
            or not isinstance(principal.actor_id, str) or not principal.actor_id.strip()
            or not isinstance(principal.session_id, str) or not principal.session_id.strip()
            or not isinstance(principal.permissions, frozenset)
            or principal.role != "admin"
            or self.RESOLVE_PERMISSION not in principal.permissions
        ):
            raise PermissionError("Administrator recovery permission is required.")
        if not self._audit_log.verify_chain():
            raise RuntimeError("approval_audit_integrity_check_failed")
        event_id = self._audit_log.append_recovery_resolution(
            candidate={
                "pending_id_hash": candidate.pending_id_hash,
                "actor_hash": candidate.actor_hash,
                "skill_id": candidate.skill_id,
                "started_event_id": candidate.started_event_id,
            },
            operator_id=principal.actor_id, decision=decision, reason=reason,
        )
        if not self._audit_log.verify_chain():
            raise RuntimeError("approval_audit_integrity_check_failed")
        return event_id
