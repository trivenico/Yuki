"""Fail-closed discovery of approval executions requiring reconciliation."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import threading
from functools import wraps
from typing import Any

from core.approval_audit import SQLiteApprovalAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from automation.workflow_approval import AuthenticatedPrincipal



def _scanner_binding_synchronized(method):
    @wraps(method)
    def synchronized(self, *args, **kwargs):
        with self._binding_lock:
            return method(self, *args, **kwargs)
    return synchronized


@dataclass(frozen=True)
class ApprovalRecoveryCandidate:
    """Opaque metadata for an execution that must not be automatically replayed."""

    pending_id_hash: str
    actor_hash: str
    skill_id: str
    started_event_id: int
    started_at: str
    status: str
    execution_id: str | None = None
    call_id: str | None = None
    payload_hash: str | None = None
    ledger_status: str = "not_configured"
    ledger_records: tuple[dict[str, Any], ...] = ()


class ApprovalRecoveryScanner:
    """Find interrupted or ambiguous executions after process restart."""

    RESOLVE_PERMISSION = "approval:recovery:resolve"

    def __init__(self, audit_log: SQLiteApprovalAuditLog, execution_ledger: SQLiteToolExecutionLedger | None = None, *, principal_resolver=None, ledger_binding_resolver=None, provider_receipt_verifier=None):
        if not isinstance(audit_log, SQLiteApprovalAuditLog):
            raise TypeError("trusted_sqlite_approval_audit_required")
        if execution_ledger is not None and not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError("execution_ledger_must_be_durable_sqlite")
        if principal_resolver is not None and not callable(principal_resolver):
            raise TypeError("principal_resolver_must_be_callable")
        if ledger_binding_resolver is not None and not callable(ledger_binding_resolver):
            raise TypeError("ledger_binding_resolver_must_be_callable")
        if provider_receipt_verifier is not None and not callable(provider_receipt_verifier):
            raise TypeError("provider_receipt_verifier_must_be_callable")
        self._binding_lock = threading.RLock()
        self._audit_log = audit_log
        self._execution_ledger = execution_ledger
        self._principal_resolver = principal_resolver
        self._ledger_binding_resolver = ledger_binding_resolver
        self._provider_receipt_verifier = provider_receipt_verifier

    @property
    def audit_log(self):
        """Expose the exact audit authority used to derive recovery candidates."""
        return self._audit_log

    @property
    @_scanner_binding_synchronized
    def execution_ledger(self) -> SQLiteToolExecutionLedger | None:
        return self._execution_ledger

    @_scanner_binding_synchronized
    def attach_execution_ledger(self, ledger: SQLiteToolExecutionLedger) -> None:
        if not isinstance(ledger, SQLiteToolExecutionLedger):
            raise TypeError("execution_ledger_must_be_durable_sqlite")
        if self._execution_ledger not in (None, ledger):
            raise ValueError("recovery_scanner_already_uses_a_different_execution_ledger")
        self._execution_ledger = ledger

    def _ledger_binding(self, candidate: ApprovalRecoveryCandidate) -> dict[str, Any]:
        """Resolve an explicit trusted link between audit and ledger identities."""
        if self._ledger_binding_resolver is None:
            # MCP audit events carry a digest of the exact remote tool name,
            # plus the execution/call IDs and payload digest. This supports a
            # safe one-call binding without trusting a model or caller resolver.
            if (isinstance(candidate.skill_id, str)
                    and re.fullmatch(r"mcp:[a-f0-9]{64}:[a-f0-9]{32}", candidate.skill_id)
                    and isinstance(candidate.execution_id, str)
                    and isinstance(candidate.call_id, str)
                    and isinstance(candidate.payload_hash, str)):
                records = self._execution_ledger.list_for_execution(candidate.execution_id)
                match = [item for item in records if item.get("call_id") == candidate.call_id]
                if len(match) != 1 or hashlib.sha256(
                    str(match[0].get("tool_name", "")).encode("utf-8")
                ).hexdigest() != candidate.skill_id.split(":")[1]:
                    raise PermissionError("MCP audit identity does not match its ledger tool.")
                binding = {
                    "execution_id": candidate.execution_id,
                    "calls": ((candidate.call_id, match[0]["tool_name"], candidate.payload_hash),),
                }
            else:
                raise PermissionError("Approval-to-ledger execution identity is not configured.")
        else:
            try:
                binding = self._ledger_binding_resolver(candidate)
            except Exception as exc:
                raise PermissionError("Approval-to-ledger identity resolution failed closed.") from exc
        if not isinstance(binding, dict) or set(binding) != {"execution_id", "calls"}:
            raise PermissionError("Approval-to-ledger identity binding is invalid.")
        execution_id = binding["execution_id"]
        calls = binding["calls"]
        if (
            not isinstance(execution_id, str) or len(execution_id) != 64
            or any(char not in "0123456789abcdef" for char in execution_id)
            or not isinstance(calls, (tuple, frozenset))
            or not calls or len(calls) > 32
            or any(
                not isinstance(item, tuple) or len(item) != 3
                or not isinstance(item[0], str) or not item[0] or len(item[0]) > 64
                or not isinstance(item[1], str) or not item[1].strip() or len(item[1]) > 128
                or not isinstance(item[2], str) or len(item[2]) != 64
                or any(char not in "0123456789abcdef" for char in item[2])
                for item in calls
            )
            or len({item[0] for item in calls}) != len(calls)
        ):
            raise PermissionError("Approval-to-ledger identity binding is invalid.")
        normalized_calls = {item[0]: (item[1], item[2]) for item in calls}
        # When the audit event carries structured MCP correlation, the trusted
        # resolver must agree with that exact execution/call/digest tuple.
        if candidate.execution_id is not None:
            if (execution_id != candidate.execution_id or candidate.call_id is None
                    or candidate.payload_hash is None
                    or normalized_calls.get(candidate.call_id) is None
                    or normalized_calls[candidate.call_id][1] != candidate.payload_hash):
                raise PermissionError("Approval audit and ledger identities do not match.")
        return {"execution_id": execution_id, "calls": normalized_calls}

    @_scanner_binding_synchronized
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
                try:
                    binding = self._ledger_binding(ApprovalRecoveryCandidate(**row))
                    if not self._execution_ledger.verify_event_chain(binding["execution_id"]):
                        raise RuntimeError("tool_execution_ledger_integrity_check_failed")
                    records = self._execution_ledger.list_for_execution(binding["execution_id"])
                    if any(
                        not self._execution_ledger.verify_call_history(binding["execution_id"], item["call_id"])
                        for item in records
                    ):
                        raise RuntimeError("tool_execution_ledger_history_invalid")
                    if (
                        any(binding["calls"].get(item.get("call_id")) != (item.get("tool_name"), item.get("payload_hash")) for item in records)
                        or records and {item.get("call_id") for item in records} != set(binding["calls"])
                    ):
                        raise RuntimeError("recovery_ledger_tool_identity_mismatch")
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
                except PermissionError:
                    ledger_status = "identity_unbound"
                except RuntimeError as exc:
                    ledger_status = (
                        "ledger_integrity_failed"
                        if str(exc) == "tool_execution_ledger_integrity_check_failed"
                        else "identity_or_ledger_invalid"
                    )
                except Exception:
                    ledger_status = "identity_or_ledger_invalid"
            candidates.append(ApprovalRecoveryCandidate(
                **row, ledger_status=ledger_status, ledger_records=ledger_records
            ))
        return tuple(candidates)

    @_scanner_binding_synchronized
    def verify_provider_receipt(self, candidate: ApprovalRecoveryCandidate, *, decision: str, receipt: str) -> str:
        """Verify provider-native evidence through a host-pinned verifier and return its digest."""
        if not isinstance(candidate, ApprovalRecoveryCandidate):
            raise TypeError("approval_recovery_candidate_required")
        if decision not in {"executed", "not_executed"}:
            raise ValueError("provider_receipt_decision_invalid")
        if not isinstance(receipt, str) or not receipt.strip() or len(receipt.encode("utf-8")) > 16384:
            raise ValueError("provider_receipt_invalid")
        if self._provider_receipt_verifier is None:
            raise PermissionError("Provider-native receipt verification is not configured.")
        try:
            verified = self._provider_receipt_verifier(candidate, decision, receipt)
        except Exception as exc:
            raise PermissionError("Provider receipt verification failed closed.") from exc
        required = {"provider_id", "account_id", "receipt_id", "outcome", "verified_at"}
        if not isinstance(verified, dict) or set(verified) != required:
            raise PermissionError("Provider receipt verifier returned an invalid attestation.")
        if (any(not isinstance(verified[key], str) or not verified[key].strip() or len(verified[key]) > 256
                for key in required)
                or verified["outcome"] != decision):
            raise PermissionError("Provider receipt attestation does not match the requested decision.")
        encoded = __import__("json").dumps(
            verified, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @_scanner_binding_synchronized
    def resolve(self, candidate: ApprovalRecoveryCandidate, *, request_context=None,
                principal=None, decision: str, reason: str, provider_receipt_digest: str | None = None) -> int:
        """Record an admin-authorized decision; this never dispatches or retries."""
        if not isinstance(candidate, ApprovalRecoveryCandidate):
            raise TypeError("approval_recovery_candidate_required")
        if principal is None:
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
        if (not isinstance(decision, str)
                or decision not in {"executed", "not_executed", "unresolved"}):
            raise ValueError("invalid_recovery_decision")
        if not self._audit_log.verify_chain():
            raise RuntimeError("approval_audit_integrity_check_failed")

        ledger_records = ()
        execution_id = None
        if decision in {"executed", "not_executed"}:
            if candidate.skill_id.startswith("mcp:") and (
                not isinstance(provider_receipt_digest, str)
                or not re.fullmatch(r"[a-f0-9]{64}", provider_receipt_digest)
            ):
                raise PermissionError("Provider-native receipt verification is required for a final MCP decision.")
            if self._execution_ledger is None:
                raise PermissionError("Durable execution evidence is required for a final recovery decision.")
            binding = self._ledger_binding(candidate)
            execution_id = binding["execution_id"]
            if not self._execution_ledger.verify_event_chain(execution_id):
                raise RuntimeError("tool_execution_ledger_integrity_check_failed")
            ledger_records = tuple(self._execution_ledger.list_for_execution(execution_id))
            if any(
                not self._execution_ledger.verify_call_history(execution_id, item["call_id"])
                for item in ledger_records
            ):
                raise RuntimeError("tool_execution_ledger_history_invalid")
            if not ledger_records:
                raise PermissionError("Execution ledger contains no evidence for this recovery candidate.")
            if (
                any(binding["calls"].get(item.get("call_id")) != (item.get("tool_name"), item.get("payload_hash")) for item in ledger_records)
                or {item.get("call_id") for item in ledger_records} != set(binding["calls"])
            ):
                raise RuntimeError("recovery_ledger_tool_identity_mismatch")
            if decision == "executed":
                if any(item["state"] != "completed" for item in ledger_records):
                    raise PermissionError("Execution cannot be confirmed without completed ledger records.")
                for item in ledger_records:
                    self._execution_ledger.get_result(execution_id, item["call_id"])
            else:
                if any(item["state"] not in {"prepared", "claimed"} for item in ledger_records):
                    raise PermissionError("Non-execution cannot be confirmed after execution has started.")
                for item in ledger_records:
                    self._execution_ledger.fence_not_executed(execution_id, item["call_id"])

        event_id = self._audit_log._append_recovery_resolution(
            candidate={
                "pending_id_hash": candidate.pending_id_hash,
                "actor_hash": candidate.actor_hash,
                "skill_id": candidate.skill_id,
                "started_event_id": candidate.started_event_id,
            },
            operator_id=principal.actor_id, decision=decision, reason=reason,
            evidence_digest=provider_receipt_digest,
        )
        if not self._audit_log.verify_chain():
            raise RuntimeError("approval_audit_integrity_check_failed")
        if decision == "not_executed":
            for item in ledger_records:
                self._execution_ledger.mark_recovery_audited(
                    execution_id, item["call_id"], event_id
                )
        return event_id
