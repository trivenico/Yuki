import pytest

from core.memory_conflict_resolution import (
    MemoryConflictResolutionError,
    build_resolution_record,
)


@pytest.fixture
def conflict():
    return {
        "subject": "Yuki",
        "predicate": "default mode",
        "claims": [
            {"id": "claim-a", "value": "offline"},
            {"id": "claim-b", "value": "online"},
        ],
    }


def test_requires_explicit_owner_confirmation(conflict):
    with pytest.raises(PermissionError, match="confirmation"):
        build_resolution_record(
            conflict, owner_id="owner", decision="select_claim",
            selected_claim_id="claim-b", reason="Owner reviewed",
            owner_confirmed=False, expected_claim_ids=("claim-a", "claim-b"),
        )


def test_records_owner_selection_without_mutating_claims(conflict):
    before = repr(conflict)
    record = build_resolution_record(
        conflict, owner_id="owner", decision="select_claim",
        selected_claim_id="claim-b", reason="I corrected this setting",
        owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
        resolved_at="2026-12-17T00:00:00Z",
    )
    assert record["selected_claim_id"] == "claim-b"
    assert record["decision"] == "select_claim"
    assert record["owner_confirmed"] is True
    assert record["claim_ids"] == ["claim-a", "claim-b"]
    assert record["supersedes_resolution_id"] is None
    assert repr(conflict) == before


@pytest.mark.parametrize("decision,selected", [
    ("acknowledge_both", None),
    ("defer", None),
])
def test_nonselecting_decisions_preserve_unresolved_claims(conflict, decision, selected):
    record = build_resolution_record(
        conflict, owner_id="owner", decision=decision,
        selected_claim_id=selected, reason="Need more context",
        owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
    )
    assert record["selected_claim_id"] is None
    assert record["decision"] == decision


def test_rejects_selection_outside_conflict(conflict):
    with pytest.raises(MemoryConflictResolutionError, match="belong"):
        build_resolution_record(
            conflict, owner_id="owner", decision="select_claim",
            selected_claim_id="claim-c", reason="reviewed",
            owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
        )


def test_rejects_stale_conflict_pair(conflict):
    with pytest.raises(MemoryConflictResolutionError, match="changed"):
        build_resolution_record(
            conflict, owner_id="owner", decision="select_claim",
            selected_claim_id="claim-b", reason="reviewed",
            owner_confirmed=True, expected_claim_ids=("claim-a", "claim-c"),
        )


def test_rejects_implicit_or_unsupported_decisions(conflict):
    for decision in ("auto", "supersede", "delete"):
        with pytest.raises(MemoryConflictResolutionError):
            build_resolution_record(
                conflict, owner_id="owner", decision=decision,
                reason="reviewed", owner_confirmed=True,
                expected_claim_ids=("claim-a", "claim-b"),
            )


def test_rejects_missing_reason_and_invalid_owner(conflict):
    with pytest.raises(MemoryConflictResolutionError):
        build_resolution_record(
            conflict, owner_id="", decision="defer", reason="x",
            owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
        )
    with pytest.raises(MemoryConflictResolutionError):
        build_resolution_record(
            conflict, owner_id="owner", decision="defer", reason=" ",
            owner_confirmed=True, expected_claim_ids=("claim-a", "claim-b"),
        )



def test_rejects_control_characters_in_owner_id(conflict):
    with pytest.raises(MemoryConflictResolutionError, match="owner_id"):
        build_resolution_record(
            conflict, owner_id="owner\\nforged", decision="defer",
            reason="reviewed", owner_confirmed=True,
            expected_claim_ids=("claim-a", "claim-b"),
        )


@pytest.mark.parametrize("timestamp", [
    "yesterday", "2026-12-17T00:00:00", "2026-99-99T00:00:00Z",
])
def test_requires_timezone_aware_iso_timestamp(conflict, timestamp):
    with pytest.raises(MemoryConflictResolutionError, match="ISO-8601"):
        build_resolution_record(
            conflict, owner_id="owner", decision="defer",
            reason="reviewed", owner_confirmed=True,
            expected_claim_ids=("claim-a", "claim-b"), resolved_at=timestamp,
        )


def test_rejects_duplicate_claim_ids_in_expected_pair(conflict):
    with pytest.raises(MemoryConflictResolutionError, match="distinct"):
        build_resolution_record(
            conflict, owner_id="owner", decision="defer",
            reason="reviewed", owner_confirmed=True,
            expected_claim_ids=("claim-a", "claim-a"),
        )


def test_rejects_explicitly_empty_timestamp(conflict):
    with pytest.raises(MemoryConflictResolutionError, match="resolved_at"):
        build_resolution_record(
            conflict, owner_id="owner", decision="defer",
            reason="reviewed", owner_confirmed=True,
            expected_claim_ids=("claim-a", "claim-b"), resolved_at="",
        )
