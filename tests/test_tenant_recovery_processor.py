from __future__ import annotations

import pytest

from automation.task_ownership import TaskOwnerContext
from automation.tenant_recovery_classifier import FailureClass
from automation.tenant_recovery_journal import (
    TenantRecoveryDecisionJournal, TenantRecoveryJournalError,
)
from automation.tenant_recovery_processor import (
    TenantRecoveryDecisionBatchProcessor, TenantRecoveryDecisionProcessor,
)


def _build(tmp_path, *, state="failed", lease_expired=False):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    snapshot = {
        "task_id": "task-1", "task_version": 3, "plan_version": 2,
        "task_state": state, "approval_complete": True,
        "lease_expired": lease_expired, "evidence_digest": "b" * 64,
    }
    permissions = []
    journal = TenantRecoveryDecisionJournal(
        tmp_path / "journal.sqlite",
        authorize=lambda actor, action, resource: True,
        authorize_owner_session=lambda *args: True,
        load_snapshot=lambda context, plan, subtask: dict(snapshot),
    )
    calls = []
    processor = TenantRecoveryDecisionProcessor(
        journal, service_actor_id="recovery-service",
        authorize=lambda actor, action, resource: permissions.append((action, resource)) or True,
        retry_subtask=lambda context, decision: calls.append(("retry", decision.task_id)) or "new-task",
        recover_lease=lambda context, decision: calls.append(("lease", decision.task_id)) or "interrupted",
    )
    return owner, snapshot, journal, processor, calls, permissions


def test_retry_processing_requires_owner_approval_and_uses_exact_task(tmp_path):
    owner, _, journal, processor, calls, permissions = _build(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    with pytest.raises(PermissionError, match="owner approval"):
        processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    result = processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    assert result.outcome == "new-task"
    assert calls == [("retry", "task-1")]
    assert ("agent:retry", "plan-1") in permissions


def test_retry_processor_rejects_stale_task_before_callback(tmp_path):
    owner, snapshot, journal, processor, calls, _ = _build(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    snapshot["task_version"] += 1
    with pytest.raises(TenantRecoveryJournalError, match="stale"):
        processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    assert calls == []


def test_expired_lease_requires_owner_and_task_scoped_recovery_authorization(tmp_path):
    owner, _, journal, processor, calls, permissions = _build(
        tmp_path, state="running", lease_expired=True,
    )
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    result = processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    assert result.outcome == "interrupted"
    assert calls == [("lease", "task-1")]
    assert ("task:lease:recover", "task-1") in permissions


def test_lease_recovery_rejected_when_lease_no_longer_expired(tmp_path):
    owner, snapshot, journal, processor, calls, _ = _build(
        tmp_path, state="running", lease_expired=True,
    )
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    snapshot["lease_expired"] = False
    with pytest.raises(TenantRecoveryJournalError, match="stale"):
        processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    assert calls == []


def test_recovery_decision_is_single_use_after_success(tmp_path):
    owner, _, journal, processor, calls, _ = _build(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    assert journal.get_processing_status(
        owner=owner, actor_id="recovery-service",
        plan_id="plan-1", decision_id=decision.decision_id,
    ) == "succeeded"
    with pytest.raises(TenantRecoveryJournalError, match="already claimed"):
        processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    assert calls == [("retry", "task-1")]


def test_failed_recovery_decision_is_not_automatically_replayed(tmp_path):
    owner, _, journal, processor, calls, _ = _build(tmp_path)
    processor.retry_subtask = lambda context, decision: (
        calls.append(("retry", decision.task_id)) or (_ for _ in ()).throw(RuntimeError("backend detail"))
    )
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    with pytest.raises(TenantRecoveryJournalError, match="action failed"):
        processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    assert journal.get_processing_status(
        owner=owner, actor_id="recovery-service",
        plan_id="plan-1", decision_id=decision.decision_id,
    ) == "failed"
    with pytest.raises(TenantRecoveryJournalError, match="already claimed"):
        processor.process(owner=owner, plan_id="plan-1", decision_id=decision.decision_id)
    assert calls == [("retry", "task-1")]


def test_processing_claim_is_atomic_across_competing_processors(tmp_path):
    import threading

    owner, _, journal, processor, calls, _ = _build(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    barrier = threading.Barrier(2)
    outcomes = []

    def invoke():
        barrier.wait(timeout=5)
        try:
            outcomes.append(processor.process(
                owner=owner, plan_id="plan-1", decision_id=decision.decision_id,
            ))
        except TenantRecoveryJournalError:
            outcomes.append("blocked")

    threads = [threading.Thread(target=invoke) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert len(outcomes) == 2
    assert sum(item != "blocked" for item in outcomes) == 1
    assert calls == [("retry", "task-1")]


def test_bounded_batch_adapter_processes_only_trusted_registry_entries(tmp_path):
    owner, _, journal, processor, calls, _ = _build(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    limits = []
    batch = TenantRecoveryDecisionBatchProcessor(
        processor, owner=owner,
        list_pending=lambda context, limit: limits.append((context, limit)) or [
            ("plan-1", decision.decision_id)
        ],
    )
    assert batch(5) == 1
    assert limits == [(owner, 5)]
    assert calls == [("retry", "task-1")]


def test_bounded_batch_adapter_rejects_duplicate_or_oversized_registry(tmp_path):
    owner, _, _, processor, _, _ = _build(tmp_path)
    duplicate = TenantRecoveryDecisionBatchProcessor(
        processor, owner=owner,
        list_pending=lambda context, limit: [("plan-1", "decision-1")] * 2,
    )
    with pytest.raises(TenantRecoveryJournalError, match="duplicate"):
        duplicate(2)
    oversized = TenantRecoveryDecisionBatchProcessor(
        processor, owner=owner,
        list_pending=lambda context, limit: [("plan-1", "decision-1")] * (limit + 1),
    )
    with pytest.raises(TenantRecoveryJournalError, match="bound"):
        oversized(1)


def test_batch_processor_can_bind_directly_to_tenant_journal(tmp_path):
    owner, _, journal, processor, calls, _ = _build(tmp_path)
    decision = journal.propose(
        owner=owner, actor_id="recovery-service", plan_id="plan-1",
        subtask_id="subtask-1",
        failure_class=FailureClass.TRANSIENT_INFRASTRUCTURE,
    )
    journal.record_owner_decision(
        owner=owner, actor_id="owner-a", session_id="session",
        plan_id="plan-1", decision_id=decision.decision_id, approved=True,
    )
    batch = TenantRecoveryDecisionBatchProcessor.from_journal(
        processor, journal=journal, owner=owner,
    )
    assert batch(10) == 1
    assert calls == [("retry", "task-1")]
    assert batch(10) == 0


def test_recovery_processor_owner_annotations_resolve():
    from typing import get_type_hints

    annotations = get_type_hints(TenantRecoveryDecisionProcessor.__init__)
    assert annotations["retry_subtask"].__args__[0].__args__[0] is TaskOwnerContext
    assert annotations["recover_lease"].__args__[0].__args__[0] is TaskOwnerContext
