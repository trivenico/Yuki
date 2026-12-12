"""Owner-scoped discovery and explicit, non-replaying conversation tool recovery.

The service is deliberately separate from the HTTP authorization boundary. It
never executes tools and requires the host to expose resolution only to admins.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from core.conversation_tool_recovery_audit import (
    ConversationToolRecoveryAuditError,
    SQLiteConversationToolRecoveryAuditLog,
)
from core.tool_execution_ledger import (
    ExecutionLedgerConflict,
    SQLiteToolExecutionLedger,
)


class ConversationToolRecoveryError(RuntimeError):
    """A candidate is stale, unsafe, or could not be durably resolved."""


class ConversationToolRecoveryService:
    def __init__(self, *, conversation_store, execution_ledger,
                 audit_log: SQLiteConversationToolRecoveryAuditLog):
        if not callable(getattr(conversation_store, "list_tool_recovery_status", None)):
            raise TypeError("conversation_store_recovery_interface_required")
        if not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError("conversation_tool_execution_ledger_required")
        if not isinstance(audit_log, SQLiteConversationToolRecoveryAuditLog):
            raise TypeError("conversation_tool_recovery_audit_required")
        self._store = conversation_store
        self._ledger = execution_ledger
        self._audit = audit_log

    @staticmethod
    def _execution_id(owner_id: str, conversation_id: str, request_id: str) -> str:
        identity = json.dumps(
            ["yuki-conversation-tool-execution:v1", owner_id, conversation_id, request_id],
            ensure_ascii=False, separators=(",", ":"),
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    @staticmethod
    def _action_digest(record: dict[str, Any]) -> str:
        value = json.dumps(
            [record["execution_id"], record["call_id"], record["tool_name"],
             record["payload_hash"]],
            ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        )
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def scan(self, *, owner_id: str, conversation_id: str,
             limit: int = 50) -> tuple[dict[str, Any], ...]:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("invalid_owner_id")
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("invalid_conversation_id")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit_must_be_between_1_and_100")
        if not self._audit.verify_chain():
            raise ConversationToolRecoveryError("audit_integrity_check_failed")
        summaries = self._store.list_tool_recovery_status(
            owner_id=owner_id, conversation_id=conversation_id, limit=limit,
        )
        candidates = []
        for summary in summaries:
            request_id = summary.get("request_id")
            if not isinstance(request_id, str) or not request_id:
                continue
            execution_id = self._execution_id(owner_id, conversation_id, request_id)
            try:
                records = self._ledger.list_for_execution(execution_id)
            except Exception as exc:
                raise ConversationToolRecoveryError("execution_ledger_unavailable") from exc
            if not isinstance(records, list):
                raise ConversationToolRecoveryError("execution_ledger_response_invalid")
            for record in records:
                if (not isinstance(record, dict)
                        or record.get("execution_id") != execution_id
                        or record.get("state") not in {"prepared", "claimed", "started", "completed", "unknown"}
                        or not isinstance(record.get("call_id"), str)
                        or not isinstance(record.get("tool_name"), str)
                        or not isinstance(record.get("payload_hash"), str)):
                    raise ConversationToolRecoveryError("execution_ledger_record_invalid")
                verify_history = getattr(self._ledger, "verify_call_history", None)
                try:
                    history_valid = callable(verify_history) and verify_history(
                        execution_id, record["call_id"],
                    ) is True
                except Exception:
                    history_valid = False
                if not history_valid:
                    raise ConversationToolRecoveryError("execution_ledger_integrity_check_failed")
                latest = self._audit.latest_event(
                    owner_id=owner_id, conversation_id=conversation_id,
                    execution_id=execution_id, call_id=record["call_id"],
                )
                expected_action_digest = self._action_digest(record)
                if latest is not None and (
                    latest.get("owner_id") != owner_id
                    or latest.get("conversation_id") != conversation_id
                    or latest.get("request_id") != request_id
                    or latest.get("execution_id") != execution_id
                    or latest.get("call_id") != record["call_id"]
                    or latest.get("action_digest") != expected_action_digest
                    or latest.get("tool_name") != record["tool_name"]
                ):
                    raise ConversationToolRecoveryError("recovery_audit_identity_mismatch")
                fence = self._ledger.get_recovery_fence(execution_id, record["call_id"])
                # Reconcile a crash after the audit append but before its ledger receipt.
                if (latest is not None and latest["decision"] == "not_executed"):
                    if fence is None:
                        raise ConversationToolRecoveryError("recovery_audit_without_execution_fence")
                    if fence["audit_pending"]:
                        self._ledger.mark_recovery_audited(
                            execution_id, record["call_id"], latest["event_id"],
                        )
                        fence = self._ledger.get_recovery_fence(execution_id, record["call_id"])
                    if (fence is None or fence["audit_pending"]
                            or fence["audit_event_id"] != latest["event_id"]):
                        raise ConversationToolRecoveryError("recovery_audit_receipt_mismatch")
                elif fence is not None and not fence["audit_pending"]:
                    raise ConversationToolRecoveryError("orphaned_recovery_audit_receipt")
                # Final decisions close a candidate; unresolved remains reviewable.
                if latest is not None and latest["decision"] in {"executed", "not_executed"}:
                    continue
                prior = latest["event_id"] if latest is not None else 0
                candidates.append({
                    "owner_id": owner_id,
                    "conversation_id": conversation_id,
                    "request_id": request_id,
                    "execution_id": execution_id,
                    "call_id": record["call_id"],
                    "tool_name": record["tool_name"],
                    "payload_hash": record["payload_hash"],
                    "action_digest": self._action_digest(record),
                    "ledger_state": record["state"],
                    "last_event_id": prior,
                    "fence_audit_pending": bool(fence and fence["audit_pending"]),
                })
                if len(candidates) >= limit:
                    return tuple(candidates)
        return tuple(candidates)

    def history(self, *, owner_id: str, conversation_id: str,
                limit: int = 100) -> tuple[dict[str, Any], ...]:
        """Return bounded, owner-scoped recovery audit metadata after chain verification."""
        try:
            return tuple(self._audit.list_events(
                owner_id=owner_id, conversation_id=conversation_id, limit=limit,
            ))
        except ConversationToolRecoveryAuditError as exc:
            raise ConversationToolRecoveryError("audit_integrity_check_failed") from exc
        except (TypeError, ValueError) as exc:
            raise ConversationToolRecoveryError("recovery_history_request_invalid") from exc

    def resolve(self, candidate: dict[str, Any], *, operator_id: str,
                decision: str, reason: str) -> dict[str, Any]:
        fields = {
            "owner_id", "conversation_id", "request_id", "execution_id",
            "call_id", "tool_name", "payload_hash", "action_digest",
            "ledger_state", "last_event_id", "fence_audit_pending",
        }
        if not isinstance(candidate, dict) or set(candidate) != fields:
            raise ValueError("invalid_conversation_recovery_candidate")
        if (not isinstance(decision, str)
                or decision not in {"executed", "not_executed", "unresolved"}):
            raise ValueError("invalid_recovery_decision")
        if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 200:
            raise ValueError("invalid_operator_identity")
        if not isinstance(reason, str) or len(reason.strip()) < 12 or len(reason) > 2000:
            raise ValueError("recovery_reason_required")
        current = next((item for item in self.scan(
            owner_id=candidate["owner_id"],
            conversation_id=candidate["conversation_id"], limit=100,
        ) if item["execution_id"] == candidate["execution_id"]
          and item["call_id"] == candidate["call_id"]), None)
        if current != candidate:
            raise ConversationToolRecoveryError("recovery_candidate_stale")
        state = candidate["ledger_state"]
        if decision == "executed":
            try:
                result = self._ledger.get_result(
                    candidate["execution_id"], candidate["call_id"],
                )
            except ExecutionLedgerConflict as exc:
                raise ConversationToolRecoveryError("ledger_result_not_verified") from exc
            if (not isinstance(result, dict)
                    or result.get("tool_name") != candidate["tool_name"]
                    or result.get("payload_hash") != candidate["payload_hash"]):
                raise ConversationToolRecoveryError("ledger_result_identity_mismatch")
            # This proves durable ledger completion and result integrity only;
            # it cannot prove that a remote provider performed its side effect.
        elif decision == "not_executed":
            if state not in {"prepared", "claimed"}:
                raise ConversationToolRecoveryError("ledger_cannot_prove_non_execution")
            try:
                fenced = self._ledger.fence_not_executed(
                    candidate["execution_id"], candidate["call_id"],
                )
            except ExecutionLedgerConflict as exc:
                raise ConversationToolRecoveryError("ledger_cannot_prove_non_execution") from exc
            if (fenced.get("state") != state
                    or fenced.get("tool_name") != candidate["tool_name"]
                    or fenced.get("payload_hash") != candidate["payload_hash"]):
                raise ConversationToolRecoveryError("recovery_candidate_stale")
        # "unresolved" is an uncertainty receipt only; it never changes ledger state.
        try:
            event_id = self._audit.append_resolution(
                owner_id=candidate["owner_id"],
                conversation_id=candidate["conversation_id"],
                request_id=candidate["request_id"],
                execution_id=candidate["execution_id"],
                call_id=candidate["call_id"],
                action_digest=candidate["action_digest"],
                tool_name=candidate["tool_name"],
                actor_id=operator_id,
                decision=decision,
                reason=reason,
                expected_last_event_id=candidate["last_event_id"],
            )
        except Exception as exc:
            if decision == "not_executed":
                raise ConversationToolRecoveryError(
                    "execution_fenced_but_audit_incomplete"
                ) from exc
            if isinstance(exc, ConversationToolRecoveryAuditError):
                raise ConversationToolRecoveryError(str(exc)) from exc
            raise ConversationToolRecoveryError("recovery_audit_write_failed") from exc
        if decision == "not_executed":
            try:
                self._ledger.mark_recovery_audited(
                    candidate["execution_id"], candidate["call_id"], event_id,
                )
            except Exception as exc:
                # The audit event is durable; a subsequent scan repairs this receipt.
                raise ConversationToolRecoveryError(
                    "recovery_audit_receipt_pending_reconciliation"
                ) from exc
        # Read the committed audit decision back from the verified journal before
        # reporting success. This catches a mismatched receipt or a concurrent
        # append that superseded the decision after the initial candidate scan.
        try:
            committed = self._audit.latest_event(
                owner_id=candidate["owner_id"],
                conversation_id=candidate["conversation_id"],
                execution_id=candidate["execution_id"],
                call_id=candidate["call_id"],
            )
        except Exception as exc:
            raise ConversationToolRecoveryError("recovery_audit_commit_verification_failed") from exc
        if (not isinstance(committed, dict)
                or committed.get("event_id") != event_id
                or committed.get("request_id") != candidate["request_id"]
                or committed.get("action_digest") != candidate["action_digest"]
                or committed.get("tool_name") != candidate["tool_name"]
                or committed.get("decision") != decision):
            raise ConversationToolRecoveryError("recovery_audit_commit_mismatch")
        verify_history = getattr(self._ledger, "verify_call_history", None)
        try:
            history_valid = callable(verify_history) and verify_history(
                candidate["execution_id"], candidate["call_id"],
            ) is True
        except Exception:
            history_valid = False
        if not history_valid:
            raise ConversationToolRecoveryError("execution_ledger_commit_verification_failed")
        if decision == "not_executed":
            try:
                committed_fence = self._ledger.get_recovery_fence(
                    candidate["execution_id"], candidate["call_id"],
                )
            except Exception as exc:
                raise ConversationToolRecoveryError("recovery_fence_commit_verification_failed") from exc
            if (not isinstance(committed_fence, dict)
                    or committed_fence.get("audit_pending") is not False
                    or committed_fence.get("audit_event_id") != event_id):
                raise ConversationToolRecoveryError("recovery_fence_commit_mismatch")
        return {
            "status": "recorded", "event_id": event_id,
            "decision": decision, "request_id": candidate["request_id"],
            "execution_id": candidate["execution_id"],
            "call_id": candidate["call_id"], "ledger_state": state,
            "replay_performed": False,
            "execution_fenced": decision == "not_executed",
        }
