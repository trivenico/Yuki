import pytest
from core.structured_evidence import normalize_source_claims


def test_provider_adapter_requires_explicit_claim_identity_and_value():
    result = normalize_source_claims("task_result", [{"claim_key":"deployment.region","claim_value":"London","text":"Deployment target is London."}])
    assert result[0]["source"] == "task_result"
    assert result[0]["claim_key"] == "deployment.region"
    assert result[0]["conflict_status"] == "consistent_with_supplied_evidence"


def test_provider_adapter_does_not_extract_claims_from_free_text():
    with pytest.raises(ValueError):
        normalize_source_claims("conversation_continuity", [{"text":"The deployment target is London."}])


def test_provider_adapter_rejects_unrecognized_claim_fields():
    with pytest.raises(ValueError, match="unsupported"):
        normalize_source_claims("owner_memory", [{"claim_key":"deployment.region","claim_value":"London","text":"Saved region.","owner_id":"must-not-be-propagated"}])


def test_provider_adapter_bounds_claim_cardinality():
    claims = [{"claim_key":"a","claim_value":"x","text":"x"}] * 2
    with pytest.raises(ValueError, match="bounded"):
        normalize_source_claims("task_result", claims, max_claims=1)


def _valid_temporal_evidence():
    return {
        "contract": "yuki.temporal-evidence.v1",
        "source": "task_result",
        "source_event_at": None,
        "record_created_at": None,
        "record_updated_at": None,
        "as_of": None,
        "age_basis": "unknown",
        "age_seconds": None,
        "freshness": "not_inferred",
        "interpretation": "timestamps_and_elapsed_age_describe_provenance_or_retention_not_truth",
    }


def test_provider_adapter_accepts_only_canonical_temporal_evidence():
    temporal = _valid_temporal_evidence()
    result = normalize_source_claims("task_result", [{
        "claim_key": "deployment.region",
        "claim_value": "London",
        "text": "Deployment target is London.",
        "temporal_evidence": temporal,
    }])
    assert result[0]["temporal_evidence"] == temporal


@pytest.mark.parametrize("mutate", [
    lambda item: item.update({"freshness": "current"}),
    lambda item: item.update({"unexpected": "untrusted payload"}),
    lambda item: item.update({"age_seconds": True}),
    lambda item: item.update({"record_created_at": "2026-01-01T00:00:00"}),
    lambda item: item.update({"interpretation": "this is definitely true"}),
])
def test_provider_adapter_rejects_untrusted_or_malformed_temporal_evidence(mutate):
    temporal = _valid_temporal_evidence()
    mutate(temporal)
    with pytest.raises(ValueError):
        normalize_source_claims("task_result", [{
            "claim_key": "deployment.region",
            "claim_value": "London",
            "text": "Deployment target is London.",
            "temporal_evidence": temporal,
        }])


def test_provider_adapter_rejects_noncanonical_source_identifier():
    with pytest.raises(ValueError, match="canonical"):
        normalize_source_claims("Task-Result", [])
