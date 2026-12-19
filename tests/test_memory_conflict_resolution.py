import pytest

from core.memory_conflict_resolution import MemoryConflictResolutionError, build_resolution_record


@pytest.fixture
def conflict():
    return {"subject": "Yuki", "predicate": "default mode", "claims": [
        {"id": "claim-a", "value": "offline"}, {"id": "claim-b", "value": "online"},
    ]}


def test_requires_explicit_owner_confirmation(conflict):
    with pytest.raises(PermissionError, match="confirmation"):
        build_resolution_record(
            conflict, owner_id="owner", decision="select_claim", selected_claim_id="claim-b",
            reason="Reviewed", owner_confirmed=False, expected_claim_ids=("claim-a", "claim-b"),
        )


def test_records_owner_selection_without_mutating_claims(conflict):
    before = repr(conflict)
    record = build_resolution_record(
        conflict, owner_id="owner", decision="select_claim", selected_claim_id="claim-b",
        reason="Owner correction", owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
        resolved_at="2026-12-17T00:00:00Z",
    )
    assert record["selected_claim_id"] == "claim-b"
    assert record["claim_ids"] == ["claim-a", "claim-b"]
    assert record["owner_confirmed"] is True
    assert repr(conflict) == before


@pytest.mark.parametrize("decision", ["acknowledge_both", "defer"])
def test_nonselecting_decisions_preserve_both_claims(conflict, decision):
    record = build_resolution_record(
        conflict, owner_id="owner", decision=decision, reason="Need context",
        owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
    )
    assert record["selected_claim_id"] is None


def test_rejects_stale_pair_and_out_of_pair_selection(conflict):
    with pytest.raises(MemoryConflictResolutionError, match="changed"):
        build_resolution_record(
            conflict, owner_id="owner", decision="defer", reason="Reviewed",
            owner_confirmed=True, expected_claim_ids=("claim-a", "claim-c"),
        )
    with pytest.raises(MemoryConflictResolutionError, match="belong"):
        build_resolution_record(
            conflict, owner_id="owner", decision="select_claim", selected_claim_id="claim-c",
            reason="Reviewed", owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
        )


def test_rejects_control_characters_and_naive_timestamps(conflict):
    with pytest.raises(MemoryConflictResolutionError, match="owner_id"):
        build_resolution_record(
            conflict, owner_id="bad\nowner", decision="defer", reason="Reviewed",
            owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
        )
    with pytest.raises(MemoryConflictResolutionError, match="timezone-aware"):
        build_resolution_record(
            conflict, owner_id="owner", decision="defer", reason="Reviewed",
            owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
            resolved_at="2026-12-17T00:00:00",
        )
