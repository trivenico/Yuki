from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from core.conversation_tool_recovery import (
    ConversationToolRecoveryError,
    ConversationToolRecoveryService,
)
from core.conversation_tool_recovery_audit import SQLiteConversationToolRecoveryAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger


class _ConversationStore:
    def list_tool_recovery_status(self, *, owner_id, conversation_id, limit=50):
        assert owner_id == "owner-1"
        assert conversation_id == "conversation-123456"
        return [{
            "request_id": "request-1", "generation_status": "interrupted",
            "state": "outcome_unknown", "counts": {"call_count": 1},
        }]


def _service(tmp_path):
    ledger = SQLiteToolExecutionLedger(str(tmp_path / "ledger.sqlite"))
    audit = SQLiteConversationToolRecoveryAuditLog(str(tmp_path / "audit.sqlite"))
    service = ConversationToolRecoveryService(
        conversation_store=_ConversationStore(),
        execution_ledger=ledger, audit_log=audit,
    )
    execution_id = service._execution_id(
        "owner-1", "conversation-123456", "request-1",
    )
    return service, ledger, audit, execution_id


def _candidate(service):
    return service.scan(
        owner_id="owner-1", conversation_id="conversation-123456",
    )[0]


def test_scan_rejects_tampered_execution_ledger_history(tmp_path):
    service, ledger, _, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    with ledger._connect() as db:
        db.execute(
            "UPDATE tool_execution_events SET tool_name='safe.delete' "
            "WHERE execution_id=? AND call_id=?",
            (execution_id, "call-1"),
        )
    with pytest.raises(ConversationToolRecoveryError, match="execution_ledger_integrity_check_failed"):
        service.scan(owner_id="owner-1", conversation_id="conversation-123456")


def test_scan_rejects_audit_event_bound_to_different_action(tmp_path):
    service, ledger, audit, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    audit.append_resolution(
        owner_id="owner-1", conversation_id="conversation-123456",
        request_id="request-1", execution_id=execution_id, call_id="call-1",
        action_digest="f" * 64, tool_name="safe.lookup", actor_id="admin-1",
        decision="unresolved", reason="Review cannot determine execution outcome.",
        expected_last_event_id=0,
    )
    with pytest.raises(ConversationToolRecoveryError, match="recovery_audit_identity_mismatch"):
        service.scan(owner_id="owner-1", conversation_id="conversation-123456")


def test_scan_rejects_not_executed_audit_without_ledger_fence(tmp_path):
    service, ledger, audit, execution_id = _service(tmp_path)
    record = ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    audit.append_resolution(
        owner_id="owner-1", conversation_id="conversation-123456",
        request_id="request-1", execution_id=execution_id, call_id="call-1",
        action_digest=service._action_digest(record), tool_name="safe.lookup",
        actor_id="admin-1", decision="not_executed",
        reason="Operator claims the call did not execute.", expected_last_event_id=0,
    )
    with pytest.raises(ConversationToolRecoveryError, match="recovery_audit_without_execution_fence"):
        service.scan(owner_id="owner-1", conversation_id="conversation-123456")


def test_scan_rejects_mismatched_fence_audit_receipt(tmp_path):
    service, ledger, audit, execution_id = _service(tmp_path)
    record = ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.fence_not_executed(execution_id, "call-1")
    event_id = audit.append_resolution(
        owner_id="owner-1", conversation_id="conversation-123456",
        request_id="request-1", execution_id=execution_id, call_id="call-1",
        action_digest=service._action_digest(record), tool_name="safe.lookup",
        actor_id="admin-1", decision="not_executed",
        reason="Operator confirms the action never started.", expected_last_event_id=0,
    )
    ledger.mark_recovery_audited(execution_id, "call-1", event_id + 99)
    with pytest.raises(ConversationToolRecoveryError, match="recovery_audit_receipt_mismatch"):
        service.scan(owner_id="owner-1", conversation_id="conversation-123456")

def test_completed_result_can_be_recorded_as_executed(tmp_path):
    service, ledger, audit, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    ledger.mark_started(execution_id, "call-1")
    ledger.complete(execution_id, "call-1", '{"ok":true}')
    result = service.resolve(
        _candidate(service), operator_id="admin-1", decision="executed",
        reason="The ledger contains a checksum-verified completed result.",
    )
    assert result["decision"] == "executed"
    assert result["replay_performed"] is False
    assert service.scan(owner_id="owner-1", conversation_id="conversation-123456") == ()
    assert audit.verify_chain()


def test_resolution_does_not_acknowledge_unverified_audit_commit(tmp_path, monkeypatch):
    service, ledger, audit, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    original = audit.latest_event
    calls = {"count": 0}

    def mismatched_readback(**kwargs):
        calls["count"] += 1
        event = original(**kwargs)
        if calls["count"] > 1 and event is not None:
            return {**event, "action_digest": "f" * 64}
        return event

    monkeypatch.setattr(audit, "latest_event", mismatched_readback)
    with pytest.raises(ConversationToolRecoveryError, match="recovery_audit_commit_mismatch"):
        service.resolve(
            _candidate(service), operator_id="admin-1", decision="unresolved",
            reason="Review remains inconclusive after evidence inspection.",
        )
    assert len(audit.list_events(
        owner_id="owner-1", conversation_id="conversation-123456",
    )) == 1


def test_claimed_call_is_fenced_before_not_executed_receipt(tmp_path):
    service, ledger, audit, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    result = service.resolve(
        _candidate(service), operator_id="admin-1", decision="not_executed",
        reason="The durable ledger proves execution never started.",
    )
    assert result["decision"] == "not_executed"
    assert ledger.mark_started(execution_id, "call-1") is None
    assert ledger.get_recovery_fence(execution_id, "call-1")["audit_pending"] is False
    assert service.scan(owner_id="owner-1", conversation_id="conversation-123456") == ()
    assert audit.verify_chain()


@pytest.mark.parametrize("state", ["started", "unknown", "completed"])
def test_not_executed_rejected_after_call_may_have_started(tmp_path, state):
    service, ledger, _, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    ledger.mark_started(execution_id, "call-1")
    if state == "unknown":
        ledger.mark_unknown(execution_id, "call-1")
    elif state == "completed":
        ledger.complete(execution_id, "call-1", "done")
    with pytest.raises(ConversationToolRecoveryError):
        service.resolve(
            _candidate(service), operator_id="admin-1", decision="not_executed",
            reason="Cannot assert non-execution after start.",
        )


def test_unresolved_receipt_does_not_change_ledger_state(tmp_path):
    service, ledger, audit, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    result = service.resolve(
        _candidate(service), operator_id="admin-1", decision="unresolved",
        reason="Available evidence cannot determine the outcome.",
    )
    assert result["decision"] == "unresolved"
    assert ledger.get(execution_id, "call-1")["state"] == "claimed"
    assert audit.verify_chain()


def test_stale_candidate_rejected_after_prior_resolution(tmp_path):
    service, ledger, _, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    stale = _candidate(service)
    service.resolve(
        stale, operator_id="admin-1", decision="unresolved",
        reason="Initial review cannot determine the outcome.",
    )
    with pytest.raises(ConversationToolRecoveryError):
        service.resolve(
            stale, operator_id="admin-2", decision="unresolved",
            reason="This candidate is now stale and must be rejected.",
        )

def test_audit_failure_after_fence_is_explicit_and_never_unfences(tmp_path, monkeypatch):
    service, ledger, audit, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    candidate = _candidate(service)

    def fail_append(**kwargs):
        raise OSError("simulated audit storage outage")

    monkeypatch.setattr(audit, "append_resolution", fail_append)
    with pytest.raises(ConversationToolRecoveryError, match="execution_fenced_but_audit_incomplete"):
        service.resolve(
            candidate, operator_id="admin-1", decision="not_executed",
            reason="Ledger proves the call did not start; audit store unavailable.",
        )
    assert ledger.get(execution_id, "call-1")["state"] == "claimed"
    assert ledger.mark_started(execution_id, "call-1") is None
    fence = ledger.get_recovery_fence(execution_id, "call-1")
    assert fence is not None and fence["audit_pending"] is True
    pending = _candidate(service)
    assert pending["fence_audit_pending"] is True


def test_audit_integrity_failure_blocks_all_resolutions(tmp_path, monkeypatch):
    service, ledger, audit, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    candidate = _candidate(service)
    monkeypatch.setattr(audit, "verify_chain", lambda: False)

    with pytest.raises(ConversationToolRecoveryError, match="audit_integrity_check_failed"):
        service.resolve(
            candidate, operator_id="admin-1", decision="unresolved",
            reason="Cannot safely resolve while audit integrity is invalid.",
        )
    assert ledger.get(execution_id, "call-1")["state"] == "claimed"


def test_fence_racing_mark_started_has_exactly_one_winner(tmp_path):
    service, ledger, _, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    barrier = Barrier(2)

    def start():
        barrier.wait()
        return ledger.mark_started(execution_id, "call-1")

    def fence():
        barrier.wait()
        try:
            return ledger.fence_not_executed(execution_id, "call-1")
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        started, fenced = pool.submit(start), pool.submit(fence)
        start_result, fence_result = started.result(), fenced.result()
    if start_result is not None:
        assert isinstance(fence_result, Exception)
        assert ledger.get(execution_id, "call-1")["state"] == "started"
        assert ledger.get_recovery_fence(execution_id, "call-1") is None
    else:
        assert not isinstance(fence_result, Exception)
        assert ledger.get(execution_id, "call-1")["state"] == "claimed"
        assert ledger.get_recovery_fence(execution_id, "call-1")["audit_pending"] is True


def test_concurrent_resolution_with_same_expected_event_appends_once(tmp_path, monkeypatch):
    service, ledger, audit, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    candidate = _candidate(service)
    barrier = Barrier(2)
    append = audit.append_resolution

    def synchronized_append(**kwargs):
        barrier.wait()
        return append(**kwargs)

    monkeypatch.setattr(audit, "append_resolution", synchronized_append)

    def resolve(operator):
        try:
            return service.resolve(
                candidate, operator_id=operator, decision="unresolved",
                reason="Concurrent reviewers cannot determine the outcome.",
            )
        except ConversationToolRecoveryError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(resolve, ("admin-a", "admin-b")))
    assert sum(isinstance(item, dict) for item in results) == 1
    assert sum(isinstance(item, ConversationToolRecoveryError) for item in results) == 1
    assert len(audit.list_events(
        owner_id="owner-1", conversation_id="conversation-123456",
    )) == 1


def test_scan_reconciles_audit_event_committed_before_ledger_receipt(tmp_path, monkeypatch):
    service, ledger, _, execution_id = _service(tmp_path)
    ledger.prepare(execution_id, "call-1", "safe.lookup", {"q": "x"})
    ledger.claim(execution_id, "call-1")
    candidate = _candidate(service)
    mark = ledger.mark_recovery_audited
    calls = {"count": 0}

    def fail_once(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError("simulated ledger receipt outage")
        return mark(*args, **kwargs)

    monkeypatch.setattr(ledger, "mark_recovery_audited", fail_once)
    with pytest.raises(ConversationToolRecoveryError, match="receipt_pending_reconciliation"):
        service.resolve(
            candidate, operator_id="admin-1", decision="not_executed",
            reason="The ledger proves the handler never started.",
        )
    assert ledger.get_recovery_fence(execution_id, "call-1")["audit_pending"] is True
    assert service.scan(owner_id="owner-1", conversation_id="conversation-123456") == ()
    assert ledger.get_recovery_fence(execution_id, "call-1")["audit_pending"] is False


@pytest.mark.parametrize("decision", [None, [], {}, 1])
def test_resolve_rejects_non_string_decisions_before_scanning(tmp_path, decision):
    service, _, _, _ = _service(tmp_path)
    candidate = {
        "owner_id": "owner-1",
        "conversation_id": "conversation-123456",
        "request_id": "request-1",
        "execution_id": "a" * 64,
        "call_id": "call-1",
        "tool_name": "safe.lookup",
        "payload_hash": "b" * 64,
        "action_digest": "c" * 64,
        "ledger_state": "claimed",
        "last_event_id": 0,
        "fence_audit_pending": False,
    }
    with pytest.raises(ValueError, match="invalid_recovery_decision"):
        service.resolve(
            candidate, operator_id="admin-1", decision=decision,
            reason="The decision type must be validated before processing.",
        )
