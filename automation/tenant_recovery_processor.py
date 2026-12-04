"""Authorized, revalidated processing for narrowly supported recovery decisions.

This processor delegates the final mutation to trusted host callbacks. It does
not construct tasks, execute task code, or replay external effects itself.
Callbacks must call the existing CAS/fenced coordinator or task-store API and
must be idempotent for the supplied decision ID.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Callable

from automation.task_ownership import TaskOwnerContext
from automation.tenant_recovery_journal import (
    TenantRecoveryDecision,
    TenantRecoveryDecisionJournal,
    TenantRecoveryJournalError,
)
from automation.tenant_recovery_classifier import RecoveryAction


@dataclass(frozen=True, slots=True)
class TenantRecoveryProcessingResult:
    decision_id: str
    action: str
    outcome: object


class TenantRecoveryDecisionProcessor:
    """Gate one explicitly supported recovery mutation behind fresh checks."""

    def __init__(
        self,
        journal: TenantRecoveryDecisionJournal,
        *,
        service_actor_id: str,
        authorize: Callable[[str, str, str], bool],
        retry_subtask: Callable[[TenantOwnerContext, TenantRecoveryDecision], object],
        recover_lease: Callable[[TenantOwnerContext, TenantRecoveryDecision], object],
    ) -> None:
        if not isinstance(journal, TenantRecoveryDecisionJournal):
            raise TypeError("journal must be a TenantRecoveryDecisionJournal")
        if not isinstance(service_actor_id, str) or not service_actor_id.strip() or len(service_actor_id) > 200:
            raise ValueError("service_actor_id must be bounded non-empty text")
        if not callable(authorize) or not callable(retry_subtask) or not callable(recover_lease):
            raise TypeError("trusted authorization and action callbacks are required")
        self.journal = journal
        self.service_actor_id = service_actor_id.strip()
        self.authorize = authorize
        self.retry_subtask = retry_subtask
        self.recover_lease = recover_lease

    def _allowed(self, action: str, resource_id: str) -> bool:
        try:
            return self.authorize(self.service_actor_id, action, resource_id) is True
        except Exception:
            return False

    def process(
        self, *, owner: TaskOwnerContext, plan_id: str, decision_id: str,
    ) -> TenantRecoveryProcessingResult:
        """Revalidate and invoke exactly one approved, host-authorized action.

        The injected callbacks must use existing transactional/CAS APIs:
        retry_subtask must create a fresh task identity through the coordinator;
        recover_lease must recover only the exact task using task:lease:recover.
        Neither callback may replay external side effects.
        """
        decision = self.journal.get(
            owner=owner, actor_id=self.service_actor_id,
            plan_id=plan_id, decision_id=decision_id,
        )
        if decision.action == RecoveryAction.PROPOSE_RETRY_FOR_OWNER_APPROVAL.value:
            if not self._has_owner_approval(owner, plan_id, decision_id):
                raise PermissionError("owner approval is required for this recovery decision")
            if not self._allowed("agent:retry", plan_id):
                raise PermissionError("authorized retry processing is denied")
            expected_state = {"failed", "interrupted"}
            action = self.retry_subtask
        elif decision.action == RecoveryAction.REQUEST_AUTHORIZED_LEASE_RECOVERY.value:
            if not decision.requires_owner_approval or not self._has_owner_approval(owner, plan_id, decision_id):
                raise PermissionError("owner approval is required for this lease recovery decision")
            if not decision.requires_lease_recovery_authorization:
                raise TenantRecoveryJournalError("lease recovery proposal lacks its authorization requirement")
            if not self._allowed("task:lease:recover", decision.task_id):
                raise PermissionError("authorized lease recovery is denied")
            expected_state = {"running"}
            action = self.recover_lease
        else:
            raise TenantRecoveryJournalError("this recovery action is advisory and cannot be processed")

        snapshot = self.journal._snapshot(owner, plan_id, decision.subtask_id)
        if (
            snapshot["task_id"] != decision.task_id
            or snapshot["task_version"] != decision.task_version
            or snapshot["plan_version"] != decision.plan_version
            or snapshot["evidence_digest"] != decision.evidence_digest
            or snapshot["task_state"] != decision.task_state
            or snapshot["task_state"] not in expected_state
            or (
                decision.action == RecoveryAction.REQUEST_AUTHORIZED_LEASE_RECOVERY.value
                and snapshot["lease_expired"] is not True
            )
        ):
            raise TenantRecoveryJournalError("recovery decision is stale; reassess before processing")
        claimed = self.journal.claim_processing(
            owner=owner, actor_id=self.service_actor_id,
            plan_id=plan_id, decision_id=decision_id,
        )
        if not claimed:
            status = self.journal.get_processing_status(
                owner=owner, actor_id=self.service_actor_id,
                plan_id=plan_id, decision_id=decision_id,
            )
            raise TenantRecoveryJournalError(
                "recovery decision was already claimed; inspect authoritative state "
                f"(processing_status={status or 'unknown'})"
            )
        try:
            outcome = action(owner, decision)
        except Exception as exc:
            try:
                self.journal.finish_processing(
                    owner=owner, actor_id=self.service_actor_id,
                    plan_id=plan_id, decision_id=decision_id,
                    error_type=type(exc).__name__,
                )
            except Exception as receipt_exc:
                raise TenantRecoveryJournalError(
                    "recovery action failed and its terminal receipt could not be persisted"
                ) from receipt_exc
            # Do not leak provider, storage, or tenant details through this layer.
            raise TenantRecoveryJournalError("authorized recovery action failed") from exc
        outcome_digest = hashlib.sha256(json.dumps({
            "decision_id": decision_id,
            "action": decision.action,
            "outcome_type": type(outcome).__name__,
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.journal.finish_processing(
            owner=owner, actor_id=self.service_actor_id,
            plan_id=plan_id, decision_id=decision_id,
            outcome_digest=outcome_digest,
        )
        return TenantRecoveryProcessingResult(decision_id, decision.action, outcome)

    def _has_owner_approval(
        self, owner: TaskOwnerContext, plan_id: str, decision_id: str,
    ) -> bool:
        events = self.journal.list_events(
            owner=owner, actor_id=self.service_actor_id,
            plan_id=plan_id, decision_id=decision_id,
        )
        return any(event.event_type == "owner_approved" for event in events) and not any(
            event.event_type == "owner_rejected" for event in events
        )


class TenantRecoveryDecisionBatchProcessor:
    """Trusted bounded-registry adapter suitable for supervisor injection.

    The registry callback is operator-owned and must return only decisions
    scoped to the captured owner. Task/model payloads never select registry
    entries, callback names, or identities.
    """

    def __init__(
        self,
        processor: TenantRecoveryDecisionProcessor,
        *,
        owner: TaskOwnerContext,
        list_pending: Callable[[TaskOwnerContext, int], object],
    ) -> None:
        if not isinstance(processor, TenantRecoveryDecisionProcessor):
            raise TypeError("processor must be a TenantRecoveryDecisionProcessor")
        if type(owner) is not TaskOwnerContext:
            raise TypeError("owner must be a trusted TaskOwnerContext")
        if not callable(list_pending):
            raise TypeError("list_pending must be a trusted callable")
        self.processor = processor
        self.owner = owner
        self.list_pending = list_pending

    @classmethod
    def from_journal(
        cls,
        processor: TenantRecoveryDecisionProcessor,
        *,
        journal: TenantRecoveryDecisionJournal,
        owner: TaskOwnerContext,
    ) -> "TenantRecoveryDecisionBatchProcessor":
        """Bind the batch adapter directly to the journal's scoped ready query."""
        if type(journal) is not TenantRecoveryDecisionJournal:
            raise TypeError("journal must be a TenantRecoveryDecisionJournal")
        if processor.journal is not journal:
            raise ValueError("processor and registry must share the exact journal")
        return cls(
            processor,
            owner=owner,
            list_pending=lambda context, limit: journal.list_ready_for_processing(
                owner=context,
                actor_id=processor.service_actor_id,
                limit=limit,
            ),
        )

    def __call__(self, limit: int) -> int:
        """Process a bounded snapshot of (plan_id, decision_id) registry entries."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        entries = self.list_pending(self.owner, limit)
        if not isinstance(entries, (tuple, list)) or len(entries) > limit:
            raise TenantRecoveryJournalError("recovery registry exceeded its configured bound")
        normalized = []
        seen = set()
        for entry in entries:
            if (
                not isinstance(entry, (tuple, list)) or len(entry) != 2
                or any(not isinstance(value, str) or not value.strip() or len(value) > 128
                       or "\\x00" in value for value in entry)
            ):
                raise TenantRecoveryJournalError("recovery registry entry is malformed")
            item = (entry[0], entry[1])
            if item in seen:
                raise TenantRecoveryJournalError("recovery registry contains duplicate decisions")
            seen.add(item)
            normalized.append(item)
        processed = 0
        failures = 0
        for plan_id, decision_id in normalized:
            try:
                self.processor.process(
                    owner=self.owner, plan_id=plan_id, decision_id=decision_id,
                )
                processed += 1
            except Exception:
                failures += 1
        if failures:
            raise TenantRecoveryJournalError(
                f"{failures} recovery decisions failed or require reconciliation"
            )
        return processed
