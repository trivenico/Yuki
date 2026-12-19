import pytest

from core.memory_conflicts import MemoryConflictError, detect_memory_conflicts


def test_detects_different_values_for_same_normalized_subject_and_predicate():
    conflicts = detect_memory_conflicts([
        {"id": "a", "subject": "Yuki", "predicate": "mode", "value": "offline"},
        {"id": "b", "subject": " yuki ", "predicate": "MODE", "value": "online"},
    ])
    assert len(conflicts) == 1
    assert conflicts[0]["resolution_required"] is True
    assert conflicts[0]["selected_claim_id"] is None


def test_equivalent_unicode_values_are_not_conflicts():
    assert detect_memory_conflicts([
        {"id": "a", "subject": "Ｃａｆｅ", "predicate": "name", "value": "Café"},
        {"id": "b", "subject": "cafe", "predicate": "NAME", "value": "Cafe\u0301"},
    ]) == []


def test_does_not_select_by_recency_or_confidence():
    result = detect_memory_conflicts([
        {"id": "old", "subject": "Yuki", "predicate": "mode", "value": "offline", "created_at": "2024", "provenance": "owner_explicit"},
        {"id": "new", "subject": "Yuki", "predicate": "mode", "value": "online", "created_at": "2026", "confidence": 1.0},
    ])
    assert result[0]["selected_claim_id"] is None


def test_rejects_duplicate_ids_invalid_confidence_and_unbounded_pairs():
    claim = {"id": "a", "subject": "Yuki", "predicate": "mode", "value": "offline"}
    with pytest.raises(MemoryConflictError, match="unique"):
        detect_memory_conflicts([claim, claim])
    with pytest.raises(MemoryConflictError):
        detect_memory_conflicts([{**claim, "confidence": float("nan")}])
    claims = [{**claim, "id": str(i), "value": str(i % 2)} for i in range(20)]
    with pytest.raises(MemoryConflictError, match="conflict count"):
        detect_memory_conflicts(claims, max_conflicts=10)


def test_output_is_deterministic_across_input_order():
    claims = [
        {"id": "c", "subject": "Yuki", "predicate": "mode", "value": "online"},
        {"id": "a", "subject": "Yuki", "predicate": "mode", "value": "offline"},
        {"id": "b", "subject": "Yuki", "predicate": "mode", "value": "hybrid"},
    ]
    assert detect_memory_conflicts(claims) == detect_memory_conflicts(list(reversed(claims)))
