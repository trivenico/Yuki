"""Pure, fail-closed classification of tenant task recovery options.

This module makes recommendations only. It never mutates plans, claims leases,
approves work, retries tasks, or replays external side effects. Callers must
supply normalized state from authoritative tenant storage.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class RecoveryAction(str, Enum):
    DISPATCH_AFTER_APPROVAL = "dispatch_after_approval"
    WAIT_FOR_OWNER_APPROVAL = "wait_for_owner_approval"
    WAIT_FOR_ACTIVE_WORKER = "wait_for_active_worker"
    VERIFY_SUCCEEDED_TASK = "verify_succeeded_task"
    REQUEST_AUTHORIZED_LEASE_RECOVERY = "request_authorized_lease_recovery"
    PROPOSE_RETRY_FOR_OWNER_APPROVAL = "propose_retry_for_owner_approval"
    REQUEST_OWNER_DECISION = "request_owner_decision"
    MANUAL_REVIEW = "manual_review"


class FailureClass(str, Enum):
    TRANSIENT_INFRASTRUCTURE = "transient_infrastructure"
    PERMANENT = "permanent"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class RecoveryAssessment:
    action: RecoveryAction
    reason_code: str
    requires_owner_approval: bool
    requires_lease_recovery_authorization: bool
    safe_to_replay_automatically: bool = False


_TRANSIENT_CODES = frozenset({
    "provider_timeout",
    "provider_unavailable",
    "network_transient",
    "rate_limited",
    "worker_lost",
})


def classify_recovery(
    *,
    task_state: str,
    approval_complete: bool,
    lease_expired: bool,
    failure_class: FailureClass = FailureClass.UNKNOWN,
    retry_attempts: int = 0,
    retry_limit: int = 3,
    verification_rejected: bool = False,
) -> RecoveryAssessment:
    """Classify authoritative task state into a non-executing recovery proposal."""
    if not isinstance(task_state, str) or task_state not in {
        "queued", "running", "succeeded", "failed", "interrupted",
        "cancelled", "blocked",
    }:
        return RecoveryAssessment(
            RecoveryAction.MANUAL_REVIEW, "unknown_task_state", True, False
        )
    if type(approval_complete) is not bool or type(lease_expired) is not bool:
        raise TypeError("approval_complete and lease_expired must be booleans")
    if not isinstance(failure_class, FailureClass):
        raise TypeError("failure_class must be FailureClass")
    if type(retry_attempts) is not int or retry_attempts < 0:
        raise ValueError("retry_attempts must be a non-negative integer")
    if type(retry_limit) is not int or not 0 <= retry_limit <= 10:
        raise ValueError("retry_limit must be between 0 and 10")
    if type(verification_rejected) is not bool:
        raise TypeError("verification_rejected must be a boolean")

    if task_state == "queued":
        if not approval_complete:
            return RecoveryAssessment(
                RecoveryAction.WAIT_FOR_OWNER_APPROVAL,
                "approval_missing", True, False,
            )
        return RecoveryAssessment(
            RecoveryAction.DISPATCH_AFTER_APPROVAL,
            "approved_task_waiting_for_worker", False, False,
        )
    if task_state == "running":
        if lease_expired:
            return RecoveryAssessment(
                RecoveryAction.REQUEST_AUTHORIZED_LEASE_RECOVERY,
                "worker_lease_expired", True, True,
            )
        return RecoveryAssessment(
            RecoveryAction.WAIT_FOR_ACTIVE_WORKER,
            "worker_lease_active", False, False,
        )
    if task_state == "succeeded":
        return RecoveryAssessment(
            RecoveryAction.VERIFY_SUCCEEDED_TASK,
            "independent_verification_required", False, False,
        )
    if task_state in {"failed", "interrupted"}:
        if retry_attempts >= retry_limit:
            return RecoveryAssessment(
                RecoveryAction.REQUEST_OWNER_DECISION,
                "retry_budget_exhausted", True, False,
            )
        if verification_rejected:
            return RecoveryAssessment(
                RecoveryAction.PROPOSE_RETRY_FOR_OWNER_APPROVAL,
                "evaluator_rejected_result", True, False,
            )
        if failure_class is FailureClass.TRANSIENT_INFRASTRUCTURE:
            return RecoveryAssessment(
                RecoveryAction.PROPOSE_RETRY_FOR_OWNER_APPROVAL,
                "transient_failure_retry_candidate", True, False,
            )
        if failure_class is FailureClass.PERMANENT:
            return RecoveryAssessment(
                RecoveryAction.REQUEST_OWNER_DECISION,
                "permanent_failure", True, False,
            )
        return RecoveryAssessment(
            RecoveryAction.MANUAL_REVIEW,
            "failure_class_unverified", True, False,
        )
    if task_state == "cancelled":
        return RecoveryAssessment(
            RecoveryAction.REQUEST_OWNER_DECISION,
            "task_cancelled", True, False,
        )
    return RecoveryAssessment(
        RecoveryAction.REQUEST_OWNER_DECISION,
        "task_blocked", True, False,
    )
