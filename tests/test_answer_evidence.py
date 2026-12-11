import pytest

from core.answer_evidence import validate_answer_evidence


def _evidence():
    return [
        {
            "source": "owner_memory",
            "claim_key": "response.style",
            "claim_value": "concise",
            "conflict_status": "consistent_with_supplied_evidence",
        },
        {
            "source": "owner_memory",
            "claim_key": "deployment.region",
            "claim_value": "London",
            "conflict_status": "conflicting",
        },
        {
            "source": "task_result",
            "claim_key": "deployment.region",
            "claim_value": "Paris",
            "conflict_status": "conflicting",
        },
    ]


def test_valid_citation_must_match_an_exact_source_key_and_value():
    result = validate_answer_evidence(
        "Your saved preference is concise. [evidence:owner_memory:response.style:concise]",
        _evidence(),
    )
    assert result["valid"] is True
    assert result["citation_count"] == 1
    assert result["semantic_entailment_verified"] is False


def test_unknown_citation_fails_closed():
    result = validate_answer_evidence(
        "The system is healthy. [evidence:task_result:service.status:healthy]",
        _evidence(),
    )
    assert result["valid"] is False
    assert result["unknown_citations"] == [
        {"source": "task_result", "claim_key": "service.status", "claim_value": "healthy"},
    ]


def test_conflicting_claim_requires_citations_to_every_source_alternative():
    result = validate_answer_evidence(
        "The deployment region is London. [evidence:owner_memory:deployment.region:London]",
        _evidence(),
    )
    assert result["valid"] is False
    assert result["incomplete_conflict_keys"] == ["deployment.region"]


def test_conflicting_claim_is_reference_complete_when_all_sources_are_cited():
    result = validate_answer_evidence(
        "Sources disagree. [evidence:owner_memory:deployment.region:London] "
        "[evidence:task_result:deployment.region:Paris]",
        _evidence(),
    )
    assert result["valid"] is True
    assert result["incomplete_conflict_keys"] == []


def test_malformed_evidence_citation_fails_closed():
    result = validate_answer_evidence(
        "Claim [evidence:owner_memory:not a valid key:London]",
        _evidence(),
    )
    assert result["valid"] is False
    assert result["malformed_citation"] is True


def test_evidence_validation_rejects_unbounded_or_malformed_inputs():
    with pytest.raises(ValueError):
        validate_answer_evidence("x" * 24_001, [])
    with pytest.raises(ValueError):
        validate_answer_evidence("answer", [{"source": "bad source"}])
