"""Regression tests for the typed Brain context-provider contract."""
import pytest

from core.context_provider_result import (
    ContextProviderResult,
    reconcile_context_evidence,
)


def test_provider_result_keeps_rendered_text_separate_from_claims():
    result = ContextProviderResult(
        "owner_memory",
        '{"text":"I prefer concise answers."}',
        claims=[{
            "claim_key": "response.style",
            "claim_value": "concise",
            "text": "Owner explicitly prefers concise answers.",
        }],
        metadata={"temporal_status": "current_or_unspecified"},
    )

    assert result.rendered_text.startswith("{")
    assert result.claims[0]["source"] == "owner_memory"
    assert result.claims[0]["claim_key"] == "response.style"
    assert set(result.claims[0]) == {
        "claim_key", "claim_value", "text", "source",
    }
    # Provider-local reconciliation annotations must not leak into the
    # canonical claims passed to the cross-provider reconciliation boundary.
    reconciled = reconcile_context_evidence([result])
    assert len(reconciled) == 1
    assert reconciled[0]["conflict_status"] == "consistent_with_supplied_evidence"
    assert result.metadata == {"temporal_status": "current_or_unspecified"}


def test_provider_claims_enforce_aggregate_character_budget_at_construction():
    claims = [
        {
            "claim_key": f"fact.{index}",
            "claim_value": "value",
            "text": "x" * 32_000,
        }
        for index in range(3)
    ]
    with pytest.raises(ValueError, match="aggregate character budget"):
        ContextProviderResult("owner_memory", "reference", claims=claims)


def test_provider_result_rejects_noncanonical_source():
    with pytest.raises(ValueError):
        ContextProviderResult("Owner Memory", "reference text")


@pytest.mark.parametrize("rendered_text", ["", "   ", 42])
def test_provider_result_rejects_invalid_rendered_text(rendered_text):
    with pytest.raises(ValueError):
        ContextProviderResult("owner_memory", rendered_text)


def test_provider_metadata_is_copied_and_must_be_finite_json():
    metadata = {"nested": {"status": "ok"}}
    result = ContextProviderResult("owner_memory", "reference", metadata=metadata)
    metadata["nested"]["status"] = "mutated"
    assert result.metadata == {"nested": {"status": "ok"}}

    with pytest.raises(ValueError):
        ContextProviderResult("owner_memory", "reference", metadata={"bad": float("nan")})


def test_cross_provider_claim_conflict_is_detected_without_selecting_winner():
    memory = ContextProviderResult(
        "owner_memory", "memory reference",
        claims=[{
            "claim_key": "project.deadline",
            "claim_value": "Friday",
            "text": "Saved memory says Friday.",
        }],
    )
    task = ContextProviderResult(
        "task_result", "task reference",
        claims=[{
            "claim_key": "project.deadline",
            "claim_value": "Monday",
            "text": "Selected task says Monday.",
        }],
    )

    reconciled = reconcile_context_evidence([memory, task])

    assert len(reconciled) == 2
    assert {item["source"] for item in reconciled} == {"owner_memory", "task_result"}
    assert {item["conflict_status"] for item in reconciled} == {"conflicting"}
    assert {item["conflict_resolution"] for item in reconciled} == {"none_selected"}



def test_reconciled_prompt_index_is_compact_and_excludes_claim_prose():
    provider = ContextProviderResult(
        "owner_memory", "memory",
        claims=[{
            "claim_key": "deployment.region",
            "claim_value": "east",
            "text": "Private source prose that must not be duplicated into the evidence index.",
        }],
    )
    result = reconcile_context_evidence([provider])
    assert len(result) == 1
    assert result[0]["claim_value"] == "east"
    assert "text" not in result[0]
    assert "temporal_evidence" not in result[0]


def test_reconciled_prompt_index_preserves_validated_temporal_provenance():
    temporal = {
        "contract": "yuki.temporal-evidence.v1",
        "source": "owner_memory",
        "source_event_at": None,
        "record_created_at": None,
        "record_updated_at": None,
        "as_of": None,
        "age_basis": "unknown",
        "age_seconds": None,
        "freshness": "not_inferred",
        "interpretation": "timestamps_and_elapsed_age_describe_provenance_or_retention_not_truth",
    }
    provider = ContextProviderResult(
        "owner_memory", "memory",
        claims=[{
            "claim_key": "deployment.region",
            "claim_value": "east",
            "text": "Owner supplied east.",
            "temporal_evidence": temporal,
        }],
    )
    result = reconcile_context_evidence([provider])
    assert result[0]["temporal_evidence"] == temporal
    assert result[0]["temporal_evidence"]["freshness"] == "not_inferred"


def test_reconciled_prompt_index_fails_closed_when_output_budget_is_exceeded():
    provider = ContextProviderResult(
        "owner_memory", "memory",
        claims=[{
            "claim_key": "deployment.region",
            "claim_value": "e" * 900,
            "text": "Explicit value",
        }],
    )
    with pytest.raises(ValueError, match="output budget"):
        reconcile_context_evidence([provider])


def test_reconciled_evidence_input_has_aggregate_character_budget():
    provider = ContextProviderResult(
        "owner_memory", "memory",
        claims=[{
            "claim_key": "deployment.region",
            "claim_value": "east",
            "text": "x" * 100,
        }],
    )
    with pytest.raises(ValueError, match="input exceeds"):
        reconcile_context_evidence([provider], max_input_chars=50)

def test_unstructured_provider_results_do_not_create_claims():
    result = ContextProviderResult("conversation_continuity", "Earlier discussion text.")
    assert reconcile_context_evidence([result]) == []


def test_provider_identity_must_be_unique():
    results = [
        ContextProviderResult("owner_memory", "first"),
        ContextProviderResult("owner_memory", "second"),
    ]
    with pytest.raises(ValueError, match="unique"):
        reconcile_context_evidence(results)


def test_combined_claim_count_is_bounded_before_reconciliation():
    claims = [
        {"claim_key": f"fact.{index}", "claim_value": "yes", "text": "Explicit fact"}
        for index in range(32)
    ]
    results = [
        ContextProviderResult("owner_memory", "memory", claims=claims),
        ContextProviderResult("task_result", "task", claims=claims),
    ]
    with pytest.raises(ValueError, match="configured limit"):
        reconcile_context_evidence(results, max_claims=32)


def test_provider_count_is_bounded():
    results = [
        ContextProviderResult(f"provider_{index}", "reference")
        for index in range(17)
    ]
    with pytest.raises(ValueError, match="configured limit"):
        reconcile_context_evidence(results)


def test_provider_result_deeply_freezes_claims_and_temporal_provenance():
    temporal = {
        "contract": "yuki.temporal-evidence.v1",
        "source": "owner_memory",
        "source_event_at": None,
        "record_created_at": None,
        "record_updated_at": None,
        "as_of": None,
        "age_basis": "unknown",
        "age_seconds": None,
        "freshness": "not_inferred",
        "interpretation": "timestamps_and_elapsed_age_describe_provenance_or_retention_not_truth",
    }
    claims = [{
        "claim_key": "deployment.region",
        "claim_value": "east",
        "text": "Owner supplied east.",
        "temporal_evidence": temporal,
    }]
    result = ContextProviderResult("owner_memory", "reference", claims=claims)
    temporal["freshness"] = "current"
    claims[0]["claim_value"] = "west"
    assert result.claims[0]["claim_value"] == "east"
    assert result.claims[0]["temporal_evidence"]["freshness"] == "not_inferred"
    with pytest.raises(TypeError):
        result.claims[0]["claim_value"] = "west"
    with pytest.raises(TypeError):
        result.claims[0]["temporal_evidence"]["freshness"] = "current"


def test_provider_result_deeply_freezes_nested_metadata():
    metadata = {"nested": {"labels": ["safe", "bounded"]}}
    result = ContextProviderResult("owner_memory", "reference", metadata=metadata)
    metadata["nested"]["labels"].append("mutated")
    assert result.metadata["nested"]["labels"] == ("safe", "bounded")
    import json
    assert json.loads(json.dumps(result.metadata)) == {"nested": {"labels": ["safe", "bounded"]}}
    with pytest.raises(TypeError):
        result.metadata["nested"]["status"] = "changed"


@pytest.mark.parametrize("metadata", [
    {1: "integer key"},
    {"1": "string key", 1: "colliding key"},
    {"nested": {None: "null key"}},
    {"unsupported": object()},
])
def test_provider_metadata_rejects_noncanonical_json_shapes(metadata):
    with pytest.raises(ValueError, match="provider metadata"):
        ContextProviderResult("owner_memory", "reference", metadata=metadata)


def test_provider_metadata_rejects_excessive_nesting_and_node_count():
    nested = "leaf"
    for _ in range(18):
        nested = {"child": nested}
    with pytest.raises(ValueError, match="provider metadata"):
        ContextProviderResult("owner_memory", "reference", metadata=nested)

    broad = {"items": list(range(2_100))}
    with pytest.raises(ValueError, match="provider metadata"):
        ContextProviderResult("owner_memory", "reference", metadata=broad)


@pytest.mark.parametrize("metadata", [
    {"payload": "x" * 8_193},
    {"payload": 1 << 40_000},
])
def test_provider_metadata_rejects_oversized_primitives_before_encoding(metadata):
    with pytest.raises(ValueError, match="provider metadata"):
        ContextProviderResult("owner_memory", "reference", metadata=metadata)


def test_temporal_provenance_source_must_match_provider_identity():
    from core.temporal_evidence import build_temporal_evidence

    with pytest.raises(ValueError, match="trusted provider source"):
        ContextProviderResult(
            "owner_memory",
            "reference",
            claims=[{
                "claim_key": "deployment.region",
                "claim_value": "east",
                "text": "Owner supplied east.",
                "temporal_evidence": build_temporal_evidence("task_result"),
            }],
        )

def test_provider_metadata_temporal_provenance_must_match_provider_identity():
    from core.temporal_evidence import build_temporal_evidence

    with pytest.raises(ValueError, match="provider metadata"):
        ContextProviderResult(
            "owner_memory",
            "reference",
            metadata={"temporal_evidence": build_temporal_evidence("task_result")},
        )


def test_provider_metadata_accepts_matching_temporal_provenance():
    from core.temporal_evidence import build_temporal_evidence

    temporal = build_temporal_evidence("task_result")
    result = ContextProviderResult(
        "task_result",
        "reference",
        metadata={"temporal_evidence": temporal},
    )
    assert result.metadata["temporal_evidence"]["source"] == "task_result"
    assert result.metadata["temporal_evidence"]["freshness"] == "not_inferred"


def test_four_brain_context_sources_preserve_cross_provider_conflicts():
    from core.temporal_evidence import build_temporal_evidence

    providers = [
        ContextProviderResult(
            "owner_memory", "memory reference",
            claims=[{
                "claim_key": "service.status",
                "claim_value": "healthy",
                "text": "Previously saved status.",
                "temporal_evidence": build_temporal_evidence(
                    "owner_memory", event_at="2026-12-01T09:00:00Z",
                ),
            }],
        ),
        ContextProviderResult(
            "task_result", "selected task reference",
            claims=[{
                "claim_key": "service.status",
                "claim_value": "degraded",
                "text": "Selected task observation.",
                "temporal_evidence": build_temporal_evidence(
                    "task_result", event_at="2026-12-10T09:00:00Z",
                ),
            }],
        ),
        ContextProviderResult(
            "working_memory", "working reference",
            claims=[{
                "claim_key": "service.status",
                "claim_value": "unknown",
                "text": "Current working note.",
            }],
        ),
        ContextProviderResult(
            "conversation_continuity", "continuity reference",
            claims=[{
                "claim_key": "service.status",
                "claim_value": "healthy",
                "text": "Earlier conversation statement.",
            }],
        ),
    ]

    for ordered in (providers, list(reversed(providers))):
        reconciled = reconcile_context_evidence(ordered)
        assert len(reconciled) == 4
        assert {item["source"] for item in reconciled} == {
            "owner_memory", "task_result", "working_memory",
            "conversation_continuity",
        }
        assert {item["claim_value"] for item in reconciled} == {
            "healthy", "degraded", "unknown",
        }
        assert {item["conflict_status"] for item in reconciled} == {"conflicting"}
        assert {item["conflict_alternative_count"] for item in reconciled} == {2}
        assert {item["conflict_resolution"] for item in reconciled} == {"none_selected"}
        # Temporal provenance is intentionally not copied into the compact
        # prompt index and cannot be used to promote a newer claim to truth.
        assert all("temporal_evidence" not in item for item in reconciled)


def test_explicit_same_value_across_four_sources_is_consistent_not_conflicting():
    providers = [
        ContextProviderResult(
            source, "reference",
            claims=[{
                "claim_key": "deployment.region",
                "claim_value": "London",
                "text": f"Explicit {source} statement.",
            }],
        )
        for source in (
            "owner_memory", "task_result", "working_memory",
            "conversation_continuity",
        )
    ]

    reconciled = reconcile_context_evidence(providers)

    assert len(reconciled) == 4
    assert {item["source"] for item in reconciled} == {
        "owner_memory", "task_result", "working_memory",
        "conversation_continuity",
    }
    assert {item["conflict_status"] for item in reconciled} == {
        "consistent_with_supplied_evidence",
    }
    assert {item["conflict_alternative_count"] for item in reconciled} == {0}
    assert {item["conflict_resolution"] for item in reconciled} == {"not_required"}



def test_four_provider_record_identity_survives_compact_evidence_index():
    providers = [
        ContextProviderResult("owner_memory", "memory", claims=[{
            "claim_key": "service.status", "claim_value": "healthy",
            "text": "Saved status.", "source_record_id": "memory-42",
        }]),
        ContextProviderResult("task_result", "task", claims=[{
            "claim_key": "service.status", "claim_value": "degraded",
            "text": "Task observation.", "source_record_id": "task-17",
        }]),
        ContextProviderResult("working_memory", "working", claims=[{
            "claim_key": "service.status", "claim_value": "unknown",
            "text": "Scratchpad observation.", "source_record_id": "working-memory:abc",
            "source_sequence": 3,
        }]),
        ContextProviderResult("conversation_continuity", "continuity", claims=[{
            "claim_key": "service.status", "claim_value": "healthy",
            "text": "Earlier explicit statement.", "source_record_id": "message-9",
            "source_sequence": 12,
        }]),
    ]

    forward = reconcile_context_evidence(providers)
    reverse = reconcile_context_evidence(list(reversed(providers)))

    assert {item["source"]: item["source_record_id"] for item in forward} == {
        "owner_memory": "memory-42",
        "task_result": "task-17",
        "working_memory": "working-memory:abc",
        "conversation_continuity": "message-9",
    }
    assert {item["source"]: item.get("source_sequence") for item in forward} == {
        "owner_memory": None, "task_result": None,
        "working_memory": 3, "conversation_continuity": 12,
    }
    assert {
        (item["source"], item["claim_value"], item["conflict_status"], item["conflict_resolution"])
        for item in forward
    } == {
        (item["source"], item["claim_value"], item["conflict_status"], item["conflict_resolution"])
        for item in reverse
    }
    assert {item["conflict_status"] for item in forward} == {"conflicting"}
    assert {item["conflict_resolution"] for item in forward} == {"none_selected"}
