from __future__ import annotations

import pytest

from core.semantic_verification import (
    SemanticVerificationError,
    run_semantic_verifier,
    validate_semantic_verification,
)


def _report(claim="The service has 3 replicas.", verdict="supported", refs=(0,)):
    return {
        "schema_version": 1,
        "coverage_complete": True,
        "omitted_claims": [],
        "claims": [{
            "claim": claim,
            "verdict": verdict,
            "evidence_refs": list(refs),
        }],
    }


def test_accepts_supported_claim_with_exact_answer_and_evidence_reference():
    answer = "The service has 3 replicas."
    evidence = [{"source": "workspace_knowledge", "claim_key": "replicas", "claim_value": "3"}]
    result = validate_semantic_verification(answer, evidence, _report())
    assert result["valid"] is True
    assert result["semantic_entailment_verified"] is False
    assert result["verifier_report_accepted"] is True
    assert result["verification_scope"] == "independent_model_report_integrity_only"
    assert result["supported_count"] == 1


def test_incomplete_task_plan_projection_cannot_support_dependent_claim():
    answer = "The deployment step completed successfully."
    evidence = [
        {"kind": "source_excerpt", "source": "task_result",
         "source_record_id": "task-9"},
        {"kind": "task_plan_step_result", "source_record_id": "task-9",
         "step_id": "research", "origin": "handler_execution"},
        {"kind": "task_plan_projection_status", "source_record_id": "task-9",
         "complete": False, "omitted_step_ids": ["deploy"]},
    ]
    report = _report(
        claim=answer,
        verdict="supported",
        refs=(0, 1),
    )
    result = validate_semantic_verification(answer, evidence, report)
    assert result["valid"] is False
    assert result["uncertain_claims"] == [answer]
    assert result["claims"][0]["verdict"] == "uncertain"


def test_incomplete_task_plan_does_not_taint_unrelated_workspace_claim():
    answer = "The service has 3 replicas."
    evidence = [
        {"kind": "task_plan_projection_status", "source_record_id": "task-9",
         "complete": False, "omitted_step_ids": ["deploy"]},
        {"kind": "source_excerpt", "source": "workspace_knowledge",
         "source_record_id": "workspace-1", "claim_key": "replicas", "claim_value": "3"},
    ]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(1,)),
    )
    assert result["valid"] is True
    assert result["supported_count"] == 1


def test_model_verdict_never_claims_entailment_proof():
    result = validate_semantic_verification(
        "The service has 3 replicas.",
        [{"source": "workspace_knowledge", "claim_key": "replicas", "claim_value": "3"}],
        _report(),
    )
    assert result["verifier_report_accepted"] is True
    assert result["semantic_entailment_verified"] is False


@pytest.mark.parametrize("verdict", ["unsupported", "uncertain"])
def test_rejects_unsupported_or_uncertain_claims(verdict):
    result = validate_semantic_verification(
        "The service has 3 replicas.",
        [{"source": "workspace_knowledge", "claim_key": "replicas", "claim_value": "3"}],
        _report(verdict=verdict),
    )
    assert result["valid"] is False
    assert result["semantic_entailment_verified"] is False


def test_rejects_claim_not_present_in_answer():
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification(
            "The service has 3 replicas.", [{}],
            _report(claim="The service has 4 replicas."),
        )


@pytest.mark.parametrize("paraphrase", [
    "The service runs three replicas.",
    "There are three service instances.",
    "The service replica count equals three.",
])
def test_rejects_paraphrased_claim_instead_of_exact_answer_span(paraphrase):
    with pytest.raises(SemanticVerificationError, match="anchored"):
        validate_semantic_verification(
            "The service has 3 replicas.", [{}],
            _report(claim=paraphrase),
        )


def test_rejects_out_of_range_evidence_reference():
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification(
            "The service has 3 replicas.", [{}], _report(refs=(1,)),
        )


def test_rejects_missing_or_wrong_schema():
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification("Answer", [{}], {"schema_version": 2, "coverage_complete": True, "claims": []})


def test_rejects_unrecognized_top_level_report_fields():
    report = _report()
    report["confidence"] = 1.0
    with pytest.raises(SemanticVerificationError, match="fields"):
        validate_semantic_verification(
            "The service has 3 replicas.",
            [{"source": "workspace_knowledge"}],
            report,
        )


def test_rejects_unrecognized_claim_fields():
    report = _report()
    report["claims"][0]["reasoning"] = "untrusted free-form metadata"
    with pytest.raises(SemanticVerificationError, match="fields"):
        validate_semantic_verification(
            "The service has 3 replicas.",
            [{"source": "workspace_knowledge"}],
            report,
        )


def test_rejects_empty_claim_report_when_evidence_exists():
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification("Answer", [{}], {"schema_version": 1, "coverage_complete": True, "claims": []})


def test_missing_verifier_fails_closed():
    with pytest.raises(SemanticVerificationError):
        run_semantic_verifier(None, "An answer", [{}])


def test_no_structured_evidence_is_not_misreported_as_semantically_verified():
    result = run_semantic_verifier(None, "An answer", [])
    assert result["valid"] is True
    assert result["semantic_entailment_verified"] is False



def test_rejects_verifier_that_does_not_attest_complete_claim_coverage():
    report = _report()
    report["coverage_complete"] = False
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification(
            "The service has 3 replicas.",
            [{"source": "workspace_knowledge"}],
            report,
        )


def test_rejects_reported_omitted_claims():
    report = _report()
    report["omitted_claims"] = ["A factual claim was not evaluated."]
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification(
            "The service has 3 replicas.",
            [{"source": "workspace_knowledge"}],
            report,
        )

 
def test_rejects_report_that_omits_the_omitted_claims_field():
    report = _report()
    del report["omitted_claims"]
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification(
            "The service has 3 replicas.",
            [{"source": "workspace_knowledge"}],
            report,
        )


def test_rejects_malformed_omitted_claim_entries():
    report = _report()
    report["omitted_claims"] = [None]
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification(
            "The service has 3 replicas.",
            [{"source": "workspace_knowledge"}],
            report,
        )



def test_deterministic_coverage_rejects_an_unreviewed_second_fact():
    answer = "The service has 3 replicas. The database has 2 replicas."
    report = _report(claim="The service has 3 replicas.")
    with pytest.raises(SemanticVerificationError, match="coverage"):
        validate_semantic_verification(answer, [{}], report)


@pytest.mark.parametrize("answer", [
    "The service has 3 replicas.\n- The database has 2 replicas.",
    "| Component | Replicas |\n|---|---|\n| API | 3 replicas |\n| DB | 2 replicas |",
    "The service has 3 replicas; the database has 2 replicas.",
    "The service launched in 2025. The current version is 4.2.",
])
def test_deterministic_coverage_requires_all_structured_factual_units(answer):
    report = _report(claim="The service has 3 replicas.")
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification(answer, [{}], report)


def test_deterministic_coverage_accepts_all_answer_facts_when_reported():
    answer = "The service has 3 replicas. The database has 2 replicas."
    report = {
        "schema_version": 1,
        "coverage_complete": True,
        "omitted_claims": [],
        "claims": [
            {"claim": "The service has 3 replicas.", "verdict": "supported", "evidence_refs": [0]},
            {"claim": "The database has 2 replicas.", "verdict": "supported", "evidence_refs": [0]},
        ],
    }
    assert validate_semantic_verification(answer, [{}], report)["valid"] is True


def test_deterministic_coverage_splits_compound_factual_clauses():
    answer = "The service has 3 replicas and the database has 2 replicas."
    report = _report(claim="The service has 3 replicas")
    with pytest.raises(SemanticVerificationError, match="coverage"):
        validate_semantic_verification(answer, [{}], report)


def test_one_compound_verifier_claim_cannot_cover_multiple_factual_units():
    answer = "The service has 3 replicas and the database has 2 replicas."
    report = _report(claim=answer)
    with pytest.raises(SemanticVerificationError, match="coverage"):
        validate_semantic_verification(answer, [{}], report)


def test_negated_fact_cannot_be_covered_by_opposite_polarity_claim():
    answer = "The endpoint is not available."
    report = _report(claim="The endpoint is available.")
    with pytest.raises(SemanticVerificationError):
        validate_semantic_verification(answer, [{}], report)



def test_untrusted_task_output_claim_requires_explicit_attribution():
    answer = "The service has 3 replicas."
    evidence = [{
        "kind": "source_excerpt",
        "source": "task_result",
        "source_record_id": "task-9",
        "trust": "untrusted_reference",
    }]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0,)),
    )
    assert result["valid"] is False
    assert result["uncertain_claims"] == [answer]


def test_untrusted_task_output_is_accepted_when_answer_attributes_it():
    answer = "The task result reports that the service has 3 replicas."
    evidence = [{
        "kind": "source_excerpt",
        "source": "task_result",
        "source_record_id": "task-9",
        "trust": "untrusted_reference",
    }]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0,)),
    )
    assert result["valid"] is True
    assert result["supported_count"] == 1


def test_untrusted_task_step_output_requires_attribution():
    answer = "The deploy step completed successfully."
    evidence = [{
        "kind": "task_plan_step_result",
        "source": "task_plan_step_result",
        "source_record_id": "task-9",
        "step_id": "deploy",
        "origin": "handler_execution",
        "trust": "untrusted_reference",
    }]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0,)),
    )
    assert result["valid"] is False
    assert result["uncertain_claims"] == [answer]


def test_task_result_structured_claim_requires_attribution_without_trust_flag():
    answer = "The service has 3 replicas."
    evidence = [{
        "source": "task_result",
        "claim_key": "service.replicas",
        "claim_value": "3",
        "conflict_status": "consistent_with_supplied_evidence",
    }]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0,)),
    )
    assert result["valid"] is False
    assert result["uncertain_claims"] == [answer]


@pytest.mark.parametrize(("source", "answer"), [
    ("owner_memory", "The service is healthy."),
    ("working_memory", "The service is healthy."),
    ("conversation_continuity", "The service is healthy."),
    ("workspace_knowledge", "The service is healthy."),
])
def test_persisted_or_retrieved_claim_requires_source_attribution(source, answer):
    evidence = [{
        "source": source,
        "claim_key": "service.status",
        "claim_value": "healthy",
        "conflict_status": "consistent_with_supplied_evidence",
    }]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0,)),
    )
    assert result["valid"] is False
    assert result["uncertain_claims"] == [answer]


def test_workspace_excerpt_requires_documentary_attribution():
    answer = "The document states that the service is healthy."
    evidence = [{
        "kind": "source_excerpt",
        "provider_source": "workspace_knowledge",
        "source": "operations-runbook.pdf",
        "source_record_id": "chunk-4",
        "content": "Service status: healthy",
    }]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0,)),
    )
    assert result["valid"] is True
    assert result["supported_count"] == 1


def test_operator_recovered_step_claim_requires_explicit_recovery_wording():
    answer = "The publish step completed."
    evidence = [
        {"kind": "source_excerpt", "source": "task_result", "source_record_id": "task-9"},
        {"kind": "task_plan_step_result", "source": "task_plan_step_result",
         "source_record_id": "task-9", "step_id": "publish",
         "origin": "operator_recovery",
         "provenance": {"origin": "operator_recovery", "trust": "untrusted_data"}},
    ]
    report = _report(claim=answer, refs=(0,))
    result = validate_semantic_verification(answer, evidence, report)
    assert result["valid"] is False
    assert result["uncertain_claims"] == [answer]


def test_operator_recovered_step_claim_is_accepted_with_explicit_provenance():
    answer = "The publish step was operator-confirmed as recovered."
    evidence = [
        {"kind": "source_excerpt", "source": "task_result", "source_record_id": "task-9"},
        {"kind": "task_plan_step_result", "source": "task_plan_step_result",
         "source_record_id": "task-9", "step_id": "publish",
         "origin": "operator_recovery",
         "provenance": {"origin": "operator_recovery", "trust": "untrusted_data"}},
    ]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0,)),
    )
    assert result["valid"] is True



def test_multi_source_claim_requires_attribution_to_every_cited_source():
    answer = "According to the document, the service is healthy."
    evidence = [
        {"source": "owner_memory", "claim_key": "service.status", "claim_value": "healthy"},
        {"provider_source": "workspace_knowledge", "source": "ops.pdf",
         "content": "Service status: healthy"},
    ]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0, 1)),
    )
    assert result["valid"] is False
    assert result["uncertain_claims"] == [answer]


def test_multi_source_claim_is_accepted_when_every_source_is_attributed():
    answer = "According to the saved memory and the document, the service is healthy."
    evidence = [
        {"source": "owner_memory", "claim_key": "service.status", "claim_value": "healthy"},
        {"provider_source": "workspace_knowledge", "source": "ops.pdf",
         "content": "Service status: healthy"},
    ]
    result = validate_semantic_verification(
        answer, evidence, _report(claim=answer, refs=(0, 1)),
    )
    assert result["valid"] is True
    assert result["supported_count"] == 1
