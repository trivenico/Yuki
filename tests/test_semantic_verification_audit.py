from __future__ import annotations

import sqlite3

import pytest

from core.semantic_verification_audit import SemanticVerificationAuditStore


def test_audit_persists_digests_and_bounded_metadata_without_raw_content(tmp_path):
    path = tmp_path / "yuki.sqlite3"
    store = SemanticVerificationAuditStore(path, retention_days=30)
    answer = "The report states revenue increased."
    evidence = [{
        "source": "workspace_knowledge",
        "source_record_id": "private-record-123",
        "claim_key": "revenue-growth",
    }]
    report = {
        "valid": True,
        "claim_count": 1,
        "supported_count": 1,
        "unsupported_claims": [],
        "uncertain_claims": [],
    }

    assert store.record(
        owner_id="owner-a", conversation_id="conversation-a",
        answer=answer, evidence=evidence,
        verifier_identity=("providers.OpenAI", "verifier-model", "https://verifier.invalid"),
        report=report, reason_code="all_claims_supported",
    ) is True

    with sqlite3.connect(path) as db:
        row = db.execute(
            "SELECT owner_id, conversation_id, answer_sha256, evidence_refs_json, "
            "verifier_identity_json, outcome, claim_count FROM semantic_verification_audit"
        ).fetchone()

    assert row[0:2] == ("owner-a", "conversation-a")
    assert row[2] != answer
    assert len(row[2]) == 64
    assert answer not in row[3]
    assert "private-record-123" not in row[3]
    assert "verifier-model" in row[4]
    assert row[5:] == ("valid", 1)


def test_audit_preserves_incomplete_task_plan_projection_metadata_privately(tmp_path):
    store = SemanticVerificationAuditStore(tmp_path / "yuki.sqlite3")
    evidence = [{
        "source": "task_result",
        "source_record_id": "task-private-9",
        "kind": "task_plan_projection_status",
        "complete": False,
        "omitted_step_ids": ["deploy", "publish"],
    }]
    store.record(
        owner_id="owner-a", conversation_id="conversation-a",
        answer="The task completed.", evidence=evidence,
        verifier_identity=("verifier",), report=None,
        reason_code="verifier_execution_or_report_error",
    )
    record = store.recent(owner_id="owner-a")[0]
    projection = record["evidence_refs"][0]
    assert projection["kind"] == "task_plan_projection_status"
    assert projection["projection_complete"] is False
    assert projection["omitted_step_count"] == 2
    assert projection["omitted_step_ids_digest"]
    assert "deploy" not in str(record)
    assert "task-private-9" not in str(record)


def test_audit_rejects_malformed_task_plan_projection_metadata(tmp_path):
    store = SemanticVerificationAuditStore(tmp_path / "yuki.sqlite3")
    with pytest.raises(ValueError):
        store.record(
            owner_id="owner-a", conversation_id="conversation-a",
            answer="answer",
            evidence=[{"kind": "task_plan_projection_status",
                       "complete": False, "omitted_step_ids": ["", None]}],
            verifier_identity=(), report=None,
        )


@pytest.mark.parametrize("bad_owner", ["", "x" * 201, None])
def test_audit_rejects_invalid_owner_scope(tmp_path, bad_owner):
    store = SemanticVerificationAuditStore(tmp_path / "yuki.sqlite3")
    with pytest.raises(ValueError):
        store.record(
            owner_id=bad_owner, conversation_id="conversation-a",
            answer="answer", evidence=[], verifier_identity=(),
            report=None,
        )


def test_audit_rejects_oversized_evidence(tmp_path):
    store = SemanticVerificationAuditStore(tmp_path / "yuki.sqlite3")
    with pytest.raises(ValueError):
        store.record(
            owner_id="owner-a", conversation_id="conversation-a",
            answer="answer", evidence=[{}] * 33,
            verifier_identity=(), report=None,
        )

def test_recent_audit_history_is_owner_scoped(tmp_path):
    store = SemanticVerificationAuditStore(tmp_path / "yuki.sqlite3")
    for owner in ("owner-a", "owner-b"):
        store.record(
            owner_id=owner, conversation_id="conversation",
            answer="answer", evidence=[], verifier_identity=(),
            report={"valid": False, "claim_count": 1, "supported_count": 0,
                    "unsupported_claims": ["claim"], "uncertain_claims": []},
            reason_code="unsupported_or_uncertain_claim",
        )

    assert [item["outcome"] for item in store.recent(owner_id="owner-a")] == ["invalid"]
    assert len(store.recent(owner_id="owner-a")) == 1
    assert len(store.recent(owner_id="owner-b")) == 1
