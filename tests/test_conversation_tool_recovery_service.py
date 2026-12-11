from __future__ import annotations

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
