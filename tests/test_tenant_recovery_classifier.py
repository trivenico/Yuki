from __future__ import annotations

import pytest

from automation.tenant_recovery_classifier import (
    FailureClass,
    RecoveryAction,
    classify_recovery,
)


@pytest.mark.parametrize(
    ("kwargs", "action", "reason"),
    [
        ({"task_state": "queued", "approval_complete": False, "lease_expired": False},
         RecoveryAction.WAIT_FOR_OWNER_APPROVAL, "approval_missing"),
        ({"task_state": "queued", "approval_complete": True, "lease_expired": False},
         RecoveryAction.DISPATCH_AFTER_APPROVAL, "approved_task_waiting_for_worker"),
        ({"task_state": "running", "approval_complete": True, "lease_expired": False},
         RecoveryAction.WAIT_FOR_ACTIVE_WORKER, "worker_lease_active"),
        ({"task_state": "running", "approval_complete": True, "lease_expired": True},
         RecoveryAction.REQUEST_AUTHORIZED_LEASE_RECOVERY, "worker_lease_expired"),
        ({"task_state": "succeeded", "approval_complete": True, "lease_expired": False},
         RecoveryAction.VERIFY_SUCCEEDED_TASK, "independent_verification_required"),
        ({"task_state": "failed", "approval_complete": True, "lease_expired": False,
          "failure_class": FailureClass.TRANSIENT_INFRASTRUCTURE},
         RecoveryAction.PROPOSE_RETRY_FOR_OWNER_APPROVAL, "transient_failure_retry_candidate"),
        ({"task_state": "failed", "approval_complete": True, "lease_expired": False,
          "failure_class": FailureClass.PERMANENT},
         RecoveryAction.REQUEST_OWNER_DECISION, "permanent_failure"),
        ({"task_state": "failed", "approval_complete": True, "lease_expired": False},
         RecoveryAction.MANUAL_REVIEW, "failure_class_unverified"),
        ({"task_state": "cancelled", "approval_complete": False, "lease_expired": False},
         RecoveryAction.REQUEST_OWNER_DECISION, "task_cancelled"),
    ],
)
def test_recovery_classification_is_explicit_and_non_executing(kwargs, action, reason):
    result = classify_recovery(**kwargs)
    assert result.action is action
    assert result.reason_code == reason
    assert result.safe_to_replay_automatically is False


def test_retry_budget_exhaustion_overrides_transient_classification():
    result = classify_recovery(
        task_state="failed", approval_complete=True, lease_expired=False,
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
        retry_attempts=3, retry_limit=3,
    )
    assert result.action is RecoveryAction.REQUEST_OWNER_DECISION
    assert result.reason_code == "retry_budget_exhausted"


def test_evaluator_rejection_requires_owner_approved_retry():
    result = classify_recovery(
        task_state="failed", approval_complete=True, lease_expired=False,
        verification_rejected=True,
    )
    assert result.action is RecoveryAction.PROPOSE_RETRY_FOR_OWNER_APPROVAL
    assert result.requires_owner_approval


def test_unknown_state_and_invalid_inputs_fail_closed():
    assert classify_recovery(
        task_state="mystery", approval_complete=False, lease_expired=False
    ).action is RecoveryAction.MANUAL_REVIEW
    with pytest.raises(TypeError):
        classify_recovery(task_state="queued", approval_complete=1, lease_expired=False)
    with pytest.raises(ValueError):
        classify_recovery(
            task_state="failed", approval_complete=True, lease_expired=False,
            retry_attempts=-1,
        )
