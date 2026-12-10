import hashlib
import json
from types import SimpleNamespace

import pytest

from automation.specialist_handoff import build_specialist_handoff


def _run(*, owner_hash="a" * 64, state="succeeded", output="reviewed evidence",
         specialist="research", verified=False):
    return SimpleNamespace(
        run_id="task-123",
        owner_hash=owner_hash,
        state=state,
        result={
            "schema_version": 1,
            "specialist": specialist,
            "output_kind": "analysis_text",
            "provenance": {
                "evidence_basis": "supplied_material_only",
                "verified_externally": verified,
            },
            "output": output,
        },
    )


def test_handoff_binds_owner_task_agent_and_content_digest():
    run = _run()
    rendered = build_specialist_handoff(
        plan_id="plan-1",
        source_subtask_id="research-step",
        source_task_id="task-123",
        source_agent_id="research",
        expected_owner_hash="a" * 64,
        task_run=run,
    )
    record = json.loads(rendered)
    assert record["source"] == "specialist_task_result"
    assert record["trust"] == "untrusted_reference"
    assert record["authority"] == "none"
    assert record["plan_id"] == "plan-1"
    assert record["source_task_id"] == "task-123"
    assert record["source_agent_id"] == "research"
    assert record["owner_scope_sha256"] == "a" * 64
    assert record["result_sha256"] == hashlib.sha256(
        b"reviewed evidence"
    ).hexdigest()
    assert record["verified_externally"] is False


def test_handoff_rejects_cross_owner_result():
    with pytest.raises(PermissionError):
        build_specialist_handoff(
            plan_id="plan-1",
            source_subtask_id="research-step",
            source_task_id="task-123",
            source_agent_id="research",
            expected_owner_hash="a" * 64,
            task_run=_run(owner_hash="b" * 64),
        )


def test_handoff_rejects_incomplete_or_wrong_identity_result():
    with pytest.raises(ValueError, match="not complete"):
        build_specialist_handoff(
            plan_id="plan-1", source_subtask_id="research-step",
            source_task_id="task-123", source_agent_id="research",
            expected_owner_hash="a" * 64, task_run=_run(state="running"),
        )
    with pytest.raises(ValueError, match="identity mismatch"):
        build_specialist_handoff(
            plan_id="plan-1", source_subtask_id="research-step",
            source_task_id="task-123", source_agent_id="coding",
            expected_owner_hash="a" * 64, task_run=_run(),
        )


def test_handoff_rejects_untrusted_provenance_claims_and_unbounded_output():
    with pytest.raises(ValueError, match="provenance"):
        build_specialist_handoff(
            plan_id="plan-1", source_subtask_id="research-step",
            source_task_id="task-123", source_agent_id="research",
            expected_owner_hash="a" * 64, task_run=_run(verified=True),
        )
    with pytest.raises(ValueError, match="output"):
        build_specialist_handoff(
            plan_id="plan-1", source_subtask_id="research-step",
            source_task_id="task-123", source_agent_id="research",
            expected_owner_hash="a" * 64, task_run=_run(output="x" * 12_001),
        )
