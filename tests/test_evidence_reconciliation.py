import pytest

from core.evidence_reconciliation import reconcile_evidence


def test_same_claim_with_different_values_is_preserved_and_flagged():
    result = reconcile_evidence([
        {"claim_key": "deployment.region", "claim_value": "London", "source": "owner_memory", "text": "Region preference is London."},
        {"claim_key": "deployment.region", "claim_value": "Paris", "source": "task_result", "text": "Deployment target is Paris."},
    ])
    assert [item["claim_value"] for item in result] == ["London", "Paris"]
    assert [item["conflict_status"] for item in result] == ["conflicting", "conflicting"]
    assert all(item["conflict_resolution"] == "none_selected" for item in result)
    assert all(item["conflict_alternative_count"] == 1 for item in result)


def test_identical_claim_values_from_multiple_sources_are_not_conflicts():
    result = reconcile_evidence([
        {"claim_key": "deployment.region", "claim_value": "London", "source": "owner_memory", "text": "Saved region."},
        {"claim_key": "deployment.region", "claim_value": " london ", "source": "conversation_continuity", "text": "Earlier region statement."},
    ])
    assert len(result) == 2
    assert all(item["conflict_status"] == "consistent_with_supplied_evidence" for item in result)


def test_conflict_comparison_is_scoped_to_explicit_claim_key():
    result = reconcile_evidence([
        {"claim_key": "billing.region", "claim_value": "London", "source": "owner_memory", "text": "Billing."},
        {"claim_key": "deployment.region", "claim_value": "Paris", "source": "task_result", "text": "Deployment."},
    ])
    assert [item["conflict_status"] for item in result] == ["consistent_with_supplied_evidence"] * 2


def test_reconciliation_never_drops_records_or_uses_recency_to_choose_winner():
    result = reconcile_evidence([
        {"claim_key": "service.status", "claim_value": "healthy", "source": "owner_memory", "text": "Old status."},
        {"claim_key": "service.status", "claim_value": "degraded", "source": "task_result", "text": "New status."},
    ])
    assert len(result) == 2
    assert {item["claim_value"] for item in result} == {"healthy", "degraded"}
    assert {item["conflict_resolution"] for item in result} == {"none_selected"}


@pytest.mark.parametrize("record", [
    {"claim_key": "Bad Key", "claim_value": "x", "source": "owner_memory", "text": "x"},
    {"claim_key": "valid.key", "claim_value": "x", "source": "Owner-Memory", "text": "x"},
    {"claim_key": "valid.key", "claim_value": "", "source": "owner_memory", "text": "x"},
    {"claim_key": "valid.key", "claim_value": "x", "source": "owner_memory", "text": ""},
])
def test_malformed_evidence_fails_closed(record):
    with pytest.raises(ValueError):
        reconcile_evidence([record])


def test_reconciliation_bounds_input_cardinality():
    records = [{"claim_key": "a", "claim_value": "x", "source": "memory", "text": "x"}] * 2
    with pytest.raises(ValueError, match="configured limit"):
        reconcile_evidence(records, max_records=1)


def test_reconciliation_rejects_temporal_provenance_from_another_source():
    from core.temporal_evidence import build_temporal_evidence

    with pytest.raises(ValueError, match="evidence source"):
        reconcile_evidence([{
            "claim_key": "deployment.region",
            "claim_value": "east",
            "source": "owner_memory",
            "text": "Owner supplied east.",
            "temporal_evidence": build_temporal_evidence("task_result"),
        }])


def test_reconciliation_rejects_unrecognized_record_fields():
    with pytest.raises(ValueError, match="unsupported fields"):
        reconcile_evidence([{
            "claim_key": "deployment.region",
            "claim_value": "east",
            "source": "owner_memory",
            "text": "Owner supplied east.",
            "verified": True,
        }])


def test_unicode_canonical_equivalents_are_not_false_conflicts():
    result = reconcile_evidence([
        {"claim_key": "person.name", "claim_value": "Café", "source": "owner_memory", "text": "Saved spelling."},
        {"claim_key": "person.name", "claim_value": "Cafe\\u0301", "source": "task_result", "text": "Task spelling."},
    ])
    assert len(result) == 2
    assert all(item["conflict_status"] == "consistent_with_supplied_evidence" for item in result)

def test_newer_conflicting_evidence_never_becomes_an_automatic_winner():
    from core.temporal_evidence import build_temporal_evidence

    older = {
        "claim_key": "service.status",
        "claim_value": "healthy",
        "source": "owner_memory",
        "text": "Previously recorded service status.",
        "temporal_evidence": build_temporal_evidence(
            "owner_memory", event_at="2026-12-01T09:00:00Z",
        ),
    }
    newer = {
        "claim_key": "service.status",
        "claim_value": "degraded",
        "source": "task_result",
        "text": "Recently observed service status.",
        "temporal_evidence": build_temporal_evidence(
            "task_result", event_at="2026-12-10T09:00:00Z",
        ),
    }

    for records in ([older, newer], [newer, older]):
        result = reconcile_evidence(records)
        assert len(result) == 2
        assert {item["claim_value"] for item in result} == {"healthy", "degraded"}
        assert {item["conflict_status"] for item in result} == {"conflicting"}
        assert {item["conflict_resolution"] for item in result} == {"none_selected"}
        assert {
            item["temporal_evidence"]["source"] for item in result
        } == {"owner_memory", "task_result"}


def test_source_record_provenance_survives_reconciliation_without_affecting_conflicts():
    records = [
        {
            "claim_key": "service.status",
            "claim_value": "healthy",
            "source": "conversation_continuity",
            "text": "Historical explicit status.",
            "source_record_id": "message-1",
            "source_sequence": 7,
        },
        {
            "claim_key": "service.status",
            "claim_value": "degraded",
            "source": "task_result",
            "text": "Selected task result status.",
        },
    ]
    result = reconcile_evidence(records)
    historical = next(item for item in result if item["source"] == "conversation_continuity")
    assert historical["source_record_id"] == "message-1"
    assert historical["source_sequence"] == 7
    assert historical["conflict_status"] == "conflicting"
    assert historical["conflict_resolution"] == "none_selected"


def test_source_record_provenance_accepts_record_identity_and_validates_optional_sequence():
    base = {
        "claim_key": "service.status",
        "claim_value": "healthy",
        "source": "conversation_continuity",
        "text": "Historical explicit status.",
    }
    identified = reconcile_evidence([{**base, "source_record_id": "memory-1"}])
    assert identified[0]["source_record_id"] == "memory-1"
    with pytest.raises(ValueError, match="source record provenance"):
        reconcile_evidence([{**base, "source_record_id": "message-1", "source_sequence": 0}])
    with pytest.raises(ValueError, match="source record provenance"):
        reconcile_evidence([{**base, "source_sequence": 1}])

