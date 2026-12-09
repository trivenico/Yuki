"""Fail-closed discovery of approval executions requiring reconciliation."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.approval_audit import SQLiteApprovalAuditLog


@dataclass(frozen=True)
class ApprovalRecoveryCandidate:
    """Opaque metadata for an execution that must not be automatically replayed."""

    pending_id_hash: str
    actor_hash: str
    skill_id: str
    started_event_id: int
    started_at: str
    status: str


class ApprovalRecoveryScanner:
    """Find interrupted or ambiguous executions after process restart."""

    def __init__(self, audit_log: SQLiteApprovalAuditLog):
        if not isinstance(audit_log, SQLiteApprovalAuditLog):
            raise TypeError("trusted_sqlite_approval_audit_required")
        self._audit_log = audit_log

    def scan(self, *, limit: int = 1000) -> tuple[ApprovalRecoveryCandidate, ...]:
        # A broken audit chain invalidates recovery conclusions. Fail closed.
        if not self._audit_log.verify_chain():
            raise RuntimeError("approval_audit_integrity_check_failed")
        rows = self._audit_log.list_recovery_candidates(limit=limit)
        return tuple(ApprovalRecoveryCandidate(**row) for row in rows)

    def resolve(self, candidate: ApprovalRecoveryCandidate, *, operator_id: str,
                decision: str, reason: str) -> int:
        """Record an explicit operator decision; this never dispatches or retries."""
        if not isinstance(candidate, ApprovalRecoveryCandidate):
            raise TypeError("approval_recovery_candidate_required")
        if not self._audit_log.verify_chain():
            raise RuntimeError("approval_audit_integrity_check_failed")
        event_id = self._audit_log.append_recovery_resolution(
            candidate={
                "pending_id_hash": candidate.pending_id_hash,
                "actor_hash": candidate.actor_hash,
                "skill_id": candidate.skill_id,
                "started_event_id": candidate.started_event_id,
            },
            operator_id=operator_id, decision=decision, reason=reason,
        )
        if not self._audit_log.verify_chain():
            raise RuntimeError("approval_audit_integrity_check_failed")
        return event_id
