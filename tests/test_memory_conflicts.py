import pytest

from core.memory_conflicts import MemoryConflictError, detect_memory_conflicts


def test_detects_distinct_values_for_same_subject_and_predicate():
    conflicts = detect_memory_conflicts([
        {"id": "a", "subject": "Yuki", "predicate": "default mode", "value": "offline", "provenance": "owner_explicit"},
        {"id": "b", "subject": " yuki ", "predicate": "DEFAULT MODE", "value": "online", "provenance": "owner_corrected"},
    ])
    assert len(conflicts) == 1
    assert {claim["id"] for claim in conflicts[0]["claims"]} == {"a", "b"}
    assert conflicts[0]["resolution_required"] is True
    assert conflicts[0]["selected_claim_id"] is None


def test_normalized_equivalent_values_are_not_conflicts():
    conflicts = detect_memory_conflicts([
        {"id": "a", "subject": "Ｃａｆｅ", "predicate": "name", "value": "Café"},
        {"id": "b", "subject": "cafe", "predicate": "NAME", "value": "Cafe\u0301"},
    ])
    assert conflicts == []


def test_different_subject_or_predicate_is_not_a_conflict():
    claims = [
        {"id": "a", "subject": "Yuki", "predicate": "mode", "value": "offline"},
        {"id": "b", "subject": "Yuki", "predicate": "theme", "value": "offline"},
        {"id": "c", "subject": "Mika", "predicate": "mode", "value": "online"},
    ]
    assert detect_memory_conflicts(claims) == []


@pytest.mark.parametrize("bad", [
    {"id": "a", "subject": "", "predicate": "mode", "value": "offline"},
    {"id": "a", "subject": "Yuki", "predicate": None, "value": "offline"},
    {"id": "a", "subject": "Yuki", "predicate": "mode", "value": ""},
])
def test_rejects_incomplete_claims(bad):
    with pytest.raises(MemoryConflictError):
        detect_memory_conflicts([bad])


def test_rejects_duplicate_ids_and_unbounded_input():
    claim = {"id": "a", "subject": "Yuki", "predicate": "mode", "value": "offline"}
    with pytest.raises(MemoryConflictError, match="unique"):
        detect_memory_conflicts([claim, claim])
    with pytest.raises(MemoryConflictError, match="bound"):
        detect_memory_conflicts([claim, {**claim, "id": "b"}], max_claims=1)


def test_does_not_choose_newer_or_higher_confidence_claim():
    conflicts = detect_memory_conflicts([
        {"id": "old", "subject": "Yuki", "predicate": "mode", "value": "offline", "created_at": "2024-01-01", "provenance": "owner_explicit"},
        {"id": "new", "subject": "Yuki", "predicate": "mode", "value": "online", "created_at": "2026-01-01", "provenance": "owner_corrected", "confidence": 1.0},
    ])
    assert conflicts[0]["selected_claim_id"] is None
    assert conflicts[0]["resolution_required"] is True


def test_rejects_conflict_pair_explosion_before_returning_partial_results():
    claims = [
        {"id": f"claim-{index}", "subject": "Yuki", "predicate": "mode",
         "value": "offline" if index % 2 else "online"}
        for index in range(20)
    ]
    with pytest.raises(MemoryConflictError, match="conflict count"):
        detect_memory_conflicts(claims, max_conflicts=10)


@pytest.mark.parametrize("metadata", [
    {"provenance": {"unexpected": "object"}},
    {"created_at": 123},
    {"updated_at": "x" * 257},
    {"confidence": True},
    {"confidence": float("nan")},
    {"confidence": 1.01},
])
def test_rejects_invalid_optional_metadata(metadata):
    claim = {"id": "a", "subject": "Yuki", "predicate": "mode", "value": "offline", **metadata}
    with pytest.raises(MemoryConflictError):
        detect_memory_conflicts([claim])


def test_accepts_bounded_confidence_and_metadata_without_mutating_claims():
    claim = {
        "id": "a", "subject": "Yuki", "predicate": "mode", "value": "offline",
        "provenance": "owner_explicit", "created_at": "2026-12-17T00:00:00Z",
        "confidence": 0.75,
    }
    original = dict(claim)
    assert detect_memory_conflicts([claim]) == []
    assert claim == original



def test_conflict_output_is_deterministic_across_input_order():
    claims = [
        {"id": "claim-c", "subject": "Yuki", "predicate": "mode", "value": "online"},
        {"id": "claim-a", "subject": "Yuki", "predicate": "mode", "value": "offline"},
        {"id": "claim-b", "subject": "Yuki", "predicate": "mode", "value": "hybrid"},
    ]
    forward = detect_memory_conflicts(claims)
    reverse = detect_memory_conflicts(list(reversed(claims)))
    assert forward == reverse
    assert [
        [claim["id"] for claim in conflict["claims"]]
        for conflict in forward
    ] == [
        ["claim-a", "claim-b"],
        ["claim-a", "claim-c"],
        ["claim-b", "claim-c"],
    ]
