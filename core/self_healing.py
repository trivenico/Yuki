"""Approval-gated recovery proposals for Yuki.

Trusted callers register recovery callbacks; proposing a recovery is read-only,
and execution requires an explicit approval callback. When an audit log is
configured, execution also requires a durable pre-execution intent record.
Callbacks should implement their own narrow scope, timeouts, backup and rollback
requirements.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Callable


@dataclass(frozen=True)
class RecoveryProposal:
    action: str
    reason: str
    risk: str = "medium"


@dataclass(frozen=True)
class RecoveryResult:
    ok: bool
    status: str
    message: str
    action: str


class SelfHealingEngine:
    """A registry and approval gate, not an autonomous mutation engine."""

    MAX_ACTIONS = 50
    MAX_FIELD = 300
    ALLOWED_RISKS = frozenset({"low", "medium", "high", "critical"})

    def __init__(
        self,
        approve: Callable[[RecoveryProposal], bool] | None = None,
        *,
        audit_log=None,
    ):
        if approve is not None and not callable(approve):
            raise TypeError("approve must be callable.")
        if audit_log is not None and not callable(getattr(audit_log, "record", None)):
            raise TypeError("audit_log must provide a record(action, status) method.")
        self._actions: dict[str, tuple[str, Callable[[], object]]] = {}
        self._approve = approve
        self._audit_log = audit_log
        self._lock = RLock()

    def _record(self, action: str, status: str) -> bool:
        if self._audit_log is None:
            return True
        try:
            self._audit_log.record(action, status)
            return True
        except Exception:
            return False

    def register(self, name: str, callback: Callable[[], object], *, risk: str = "medium") -> None:
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ValueError("Action name must be non-empty and at most 80 characters.")
        if risk not in self.ALLOWED_RISKS:
            raise ValueError("Unsupported risk level.")
        if not callable(callback):
            raise TypeError("Recovery callback must be callable.")
        with self._lock:
            if name in self._actions:
                raise ValueError("Recovery action is already registered.")
            if len(self._actions) >= self.MAX_ACTIONS:
                raise ValueError("Recovery action limit reached.")
            self._actions[name] = (risk, callback)

    def propose(self, name: str, reason: str) -> RecoveryProposal:
        if not isinstance(reason, str) or not reason.strip() or len(reason) > self.MAX_FIELD:
            raise ValueError("Reason must be non-empty and bounded.")
        with self._lock:
            item = self._actions.get(name)
        if item is None:
            raise KeyError("Recovery action is not registered.")
        return RecoveryProposal(name, reason.strip(), item[0])

    def execute_approved(self, proposal: RecoveryProposal) -> RecoveryResult:
        if not isinstance(proposal, RecoveryProposal):
            return RecoveryResult(False, "blocked", "Invalid recovery proposal.", "")
        with self._lock:
            item = self._actions.get(proposal.action)
        if item is None or item[0] != proposal.risk:
            self._record(proposal.action[:80], "blocked")
            return RecoveryResult(False, "blocked", "Proposal does not match a registered action.", proposal.action[:80])
        if self._approve is None:
            self._record(proposal.action, "approval_required")
            return RecoveryResult(False, "approval_required", "No approval provider is configured.", proposal.action)
        try:
            approved = self._approve(proposal)
        except Exception:
            self._record(proposal.action, "approval_error")
            return RecoveryResult(False, "approval_error", "Approval provider failed; action was not executed.", proposal.action)
        if approved is not True:
            self._record(proposal.action, "denied")
            return RecoveryResult(False, "denied", "Recovery was not approved.", proposal.action)
        # Persist the execution intent before invoking a mutating callback. If
        # the audit store is unavailable, fail closed and do not run the action.
        if not self._record(proposal.action, "started"):
            return RecoveryResult(False, "audit_error", "Recovery audit unavailable; action was not executed.", proposal.action)
        try:
            result = item[1]()
            ok = result is True or (isinstance(result, dict) and result.get("ok") is True)
            status = "completed" if ok else "failed"
            if not self._record(proposal.action, status):
                return RecoveryResult(False, "audit_error", "Action ran but its final audit record could not be saved.", proposal.action)
            if ok:
                return RecoveryResult(True, "completed", "Recovery callback reported success.", proposal.action)
            return RecoveryResult(False, "failed", "Recovery callback did not report success.", proposal.action)
        except Exception as exc:
            if not self._record(proposal.action, "failed"):
                return RecoveryResult(False, "audit_error", "Action failed and its final audit record could not be saved.", proposal.action)
            return RecoveryResult(False, "failed", f"Recovery callback raised {type(exc).__name__}.", proposal.action)
