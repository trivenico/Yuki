from __future__ import annotations

import sqlite3

import pytest

from automation.task_ownership import TaskOwnerContext
from automation.tenant_recovery_journal import (
    TenantRecoveryDecisionJournal, TenantRecoveryJournalError,
)
from automation.tenant_recovery_classifier import FailureClass, RecoveryAction


def _setup(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    snapshot = {
        "task_id": "task-1",
        "task_version": 7,
        "plan_version": 4,
        "task_state": "failed",
        "approval_complete": True,
        "lease_expired": False,
        "evidence_digest": "a" * 64,
    }
    calls = []

    def load(context, plan_id, subtask_id):
        assert context == owner
        assert plan_id == "plan-1"
        assert subtask_id == "subtask-1"
        calls.append(True)
        return dict(snapshot)

    journal = TenantRecoveryDecisionJournal(
        tmp_path / "recovery.sqlite",
        authorize=lambda actor, action, plan: True,
        authorize_owner_session=lambda actor, session, action, plan: True,
        load_snapshot=load,
    )
    return owner, snapshot, calls, journal


def test_proposal_is_derived_from_authoritative_snapshot_and_idempotent(tmp_path):
    owner, snapshot, calls, journal = _setup(tmp_path)
    first = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    second = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    assert first == second
    assert first.action == RecoveryAction.PROPOSE_RETRY_FOR_OWNER_APPROVAL.value
    assert first.task_version == 7
    assert first.evidence_digest == "a" * 64
    assert first.requires_owner_approval is True
    assert len(calls) == 2


def test_owner_decision_is_session_bound_and_does_not_execute(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    event = journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="verified-session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    assert event.event_type == "owner_approved"
    assert event.session_digest and len(event.session_digest) == 64
    assert journal.list_events(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    ) == (event,)
    assert journal.get(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    ) == decision


def test_stale_snapshot_cannot_receive_owner_approval(tmp_path):
    owner, snapshot, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    snapshot["task_version"] += 1
    with pytest.raises(TenantRecoveryJournalError, match="stale"):
        journal.record_owner_decision(
            owner=owner, actor_id="owner-a", session_id="session",
            plan_id="plan-1", decision_id=decision.decision_id, approved=True,
        )


def test_cross_tenant_read_and_non_owner_decision_are_denied(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
    )
    other = TaskOwnerContext("tenant-b", "owner-b")
    with pytest.raises(KeyError):
        journal.get(
            owner=other, actor_id="service", plan_id="plan-1",
            decision_id=decision.decision_id,
        )
    with pytest.raises(PermissionError):
        journal.record_owner_decision(
            owner=owner, actor_id="not-owner", session_id="session",
            plan_id="plan-1", decision_id=decision.decision_id, approved=True,
        )


def test_authorization_and_snapshot_fail_closed(tmp_path):
    owner, snapshot, _, _ = _setup(tmp_path)
    denied = TenantRecoveryDecisionJournal(
        tmp_path / "denied.sqlite",
        authorize=lambda *args: False,
        authorize_owner_session=lambda *args: True,
        load_snapshot=lambda *args: snapshot,
    )
    with pytest.raises(PermissionError):
        denied.propose(owner=owner, actor_id="service", plan_id="plan-1", subtask_id="subtask-1")

    broken = TenantRecoveryDecisionJournal(
        tmp_path / "broken.sqlite",
        authorize=lambda *args: True,
        authorize_owner_session=lambda *args: True,
        load_snapshot=lambda *args: {"task_id": "task-1"},
    )
    with pytest.raises(TenantRecoveryJournalError, match="schema"):
        broken.propose(owner=owner, actor_id="service", plan_id="plan-1", subtask_id="subtask-1")


def test_decision_and_event_rows_are_immutable(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    with sqlite3.connect(journal.database_path) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "UPDATE tenant_recovery_decisions SET action='unsafe' WHERE decision_id=?",
                (decision.decision_id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "DELETE FROM tenant_recovery_decision_events WHERE decision_id=?",
                (decision.decision_id,),
            )


def test_owner_approval_is_single_use(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
    )
    args = dict(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    journal.record_owner_decision(**args)
    with pytest.raises(TenantRecoveryJournalError, match="already"):
        journal.record_owner_decision(**args)


def test_conflicting_classification_for_unchanged_snapshot_is_explicit(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1", failure_class=FailureClass.UNKNOWN,
    )
    with pytest.raises(TenantRecoveryJournalError, match="different assessment"):
        journal.propose(
            owner=owner, actor_id="service", plan_id="plan-1",
            subtask_id="subtask-1",
            failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
        )


def test_processing_claim_left_started_is_not_reacquirable_after_crash(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    assert journal.claim_processing(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    ) is True
    assert journal.get_processing_status(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    ) == "started"
    assert journal.claim_processing(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    ) is False
    assert journal.get_processing_status(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    ) == "started"


def test_processing_receipt_has_one_terminal_transition(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    assert journal.claim_processing(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    )
    journal.finish_processing(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id, error_type="RuntimeError",
    )
    with pytest.raises(TenantRecoveryJournalError, match="already terminal"):
        journal.finish_processing(
            owner=owner, actor_id="service", plan_id="plan-1",
            decision_id=decision.decision_id,
            outcome_digest="c" * 64,
        )


def test_ready_registry_lists_only_owner_approved_supported_unclaimed_decisions(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    approved = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-approved",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    pending = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-pending",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=approved.decision_id, approved=True,
    )
    assert journal.list_ready_for_processing(
        owner=owner, actor_id="service", limit=10,
    ) == (("plan-1", approved.decision_id),)
    assert journal.claim_processing(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=approved.decision_id,
    )
    assert journal.list_ready_for_processing(
        owner=owner, actor_id="service", limit=10,
    ) == ()
    assert pending.decision_id != approved.decision_id


def test_ready_registry_is_tenant_scoped_and_bounded(tmp_path):
    owner, _, _, journal = _setup(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    other = TaskOwnerContext("tenant-b", "owner-b")
    assert journal.list_ready_for_processing(
        owner=other, actor_id="service", limit=10,
    ) == ()
    with pytest.raises(ValueError):
        journal.list_ready_for_processing(owner=owner, actor_id="service", limit=0)
