from __future__ import annotations

import pytest

from automation.task_ownership import TaskOwnerContext
from automation.tenant_recovery_journal import (
    TenantRecoveryDecisionJournal, TenantRecoveryJournalError,
)


def test_owner_cannot_append_contradictory_approval_after_rejection(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    snapshot = {
        "task_id": "task-1", "task_version": 1, "plan_version": 1,
        "task_state": "failed", "approval_complete": True,
        "lease_expired": False, "evidence_digest": "c" * 64,
    }
    journal = TenantRecoveryDecisionJournal(
        tmp_path / "journal.sqlite",
        authorize=lambda *args: True,
        authorize_owner_session=lambda *args: True,
        load_snapshot=lambda *args: dict(snapshot),
    )
    decision = journal.propose(
        owner=owner, actor_id="service", plan_id="plan-1",
        subtask_id="subtask-1",
    )
    base = dict(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id,
    )
    journal.record_owner_decision(**base, approved=False)
    with pytest.raises(TenantRecoveryJournalError, match="already"):
        journal.record_owner_decision(**base, approved=True)
    events = journal.list_events(
        owner=owner, actor_id="service", plan_id="plan-1",
        decision_id=decision.decision_id,
    )
    assert [event.event_type for event in events] == ["owner_rejected"]
