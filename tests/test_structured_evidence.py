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
