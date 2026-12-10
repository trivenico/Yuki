import json

from core.working_memory import WorkingMemory


def test_render_context_prefers_newest_notes_when_relevance_is_equal():
    memory = WorkingMemory()
    memory.add(owner_id="owner", conversation_id="conversation", content="older note")
    memory.add(owner_id="owner", conversation_id="conversation", content="newer note")

    rendered = memory.render_context(
        owner_id="owner", conversation_id="conversation",
    )

    assert rendered is not None
    payload = rendered.split("\n", 1)[1]
    records = json.loads(payload)
    assert [record["content"] for record in records] == ["newer note", "older note"]
    assert all(record["source_record_id"].startswith("working-memory:") for record in records)
    assert [record["source_sequence"] for record in records] == [2, 1]


def test_render_context_prefers_relevant_note_before_newer_unrelated_note():
    memory = WorkingMemory()
    memory.add(owner_id="owner", conversation_id="conversation", content="deployment region is London")
    memory.add(owner_id="owner", conversation_id="conversation", content="unrelated preference")

    rendered = memory.render_context(
        owner_id="owner", conversation_id="conversation",
        query="deployment",
        max_chars=2000,
    )

    assert rendered is not None
    assert rendered.index("deployment region") < rendered.index("unrelated preference")


def test_render_context_never_truncates_a_note_to_fit():
    memory = WorkingMemory(max_entry_chars=2000, max_scope_chars=4000)
    memory.add(owner_id="owner", conversation_id="conversation", content="x" * 1500)
    memory.add(owner_id="owner", conversation_id="conversation", content="small note")

    rendered = memory.render_context(
        owner_id="owner", conversation_id="conversation",
        max_chars=500,
    )

    assert rendered is not None
    assert "small note" in rendered
    assert "x" * 100 in rendered is False


def test_render_context_uses_exact_serialized_size_and_keeps_smaller_ranked_notes():
    memory = WorkingMemory(max_entry_chars=2000, max_scope_chars=4000)
    memory.add(owner_id="owner", conversation_id="conversation", content="x" * 1200)
    memory.add(owner_id="owner", conversation_id="conversation", content="compact useful note")

    rendered = memory.render_context(
        owner_id="owner",
        conversation_id="conversation",
        query="useful",
        max_chars=650,
    )

    assert rendered is not None
    assert len(rendered) <= 650
    assert "compact useful note" in rendered
    assert "x" * 100 not in rendered

def test_readding_identical_note_refreshes_ttl_without_duplicate_context():
    class Clock:
        value = 100.0
        def __call__(self):
            return self.value

    clock = Clock()
    memory = WorkingMemory(ttl_seconds=300, clock=clock)
    memory.add(owner_id="owner", conversation_id="conversation", content="same note")
    clock.value += 100
    memory.add(owner_id="owner", conversation_id="conversation", content="same note")
    assert memory.read(owner_id="owner", conversation_id="conversation") == [
        {"content": "same note"}
    ]
    rendered = memory.render_context(
        owner_id="owner", conversation_id="conversation", max_chars=2000,
    )
    assert rendered is not None
    assert rendered.count('"content":"same note"') == 1
    assert '"expires_in_seconds":300' in rendered

def test_readding_case_and_whitespace_variant_refreshes_same_note():
    class Clock:
        value = 100.0
        def __call__(self):
            return self.value

    clock = Clock()
    memory = WorkingMemory(ttl_seconds=300, clock=clock)
    memory.add(owner_id="owner", conversation_id="conversation", content="Same   note")
    clock.value += 100
    memory.add(owner_id="owner", conversation_id="conversation", content=" same note ")
    assert memory.read(owner_id="owner", conversation_id="conversation") == [
        {"content": "same note"}
    ]
    rendered = memory.render_context(
        owner_id="owner", conversation_id="conversation", max_chars=2000,
    )
    assert rendered is not None
    assert rendered.count('"content":"same note"') == 1
    assert '"expires_in_seconds":300' in rendered

def test_working_memory_keeps_explicit_claims_separate_from_note_text():
    memory = WorkingMemory()
    memory.add(
        owner_id="owner", conversation_id="conversation",
        content="The service may be healthy, but this is only a note.",
        claims=[{"claim_key": "service.status", "claim_value": "degraded",
                 "text": "Operator-confirmed degraded status."}],
    )
    claims = memory.context_claims(owner_id="owner", conversation_id="conversation")
    assert len(claims) == 1
    assert claims[0]["claim_key"] == "service.status"
    assert claims[0]["claim_value"] == "degraded"
    assert claims[0]["text"] == "Operator-confirmed degraded status."
    assert claims[0]["source_record_id"].startswith("working-memory:")
    assert claims[0]["source_sequence"] == 1
    assert "claims" not in memory.read(owner_id="owner", conversation_id="conversation")[0]


def test_working_memory_never_extracts_claims_from_natural_language_notes():
    memory = WorkingMemory()
    memory.add(owner_id="owner", conversation_id="conversation",
               content="The service status is definitely healthy.")
    assert memory.context_claims(owner_id="owner", conversation_id="conversation") == ()


def test_working_memory_rejects_provider_authored_or_malformed_claim_fields():
    import pytest
    memory = WorkingMemory()
    with pytest.raises(ValueError, match="explicitly supplied canonical evidence"):
        memory.add(
            owner_id="owner", conversation_id="conversation", content="note",
            claims=[{"claim_key": "service.status", "claim_value": "healthy",
                     "text": "status", "source": "task_result"}],
        )


def test_working_memory_enforces_aggregate_explicit_claim_limit():
    import pytest
    memory = WorkingMemory(max_entries=12)
    for index in range(4):
        memory.add(
            owner_id="owner", conversation_id="conversation", content=f"note {index}",
            claims=[{"claim_key": f"service.status.{index}.{claim}",
                     "claim_value": "healthy", "text": "explicit observation"}
                    for claim in range(8)],
        )
    with pytest.raises(ValueError, match="32 explicit-claim limit"):
        memory.add(
            owner_id="owner", conversation_id="conversation", content="overflow",
            claims=[{"claim_key": "service.status.overflow",
                     "claim_value": "unknown", "text": "explicit observation"}],
        )


def test_plain_working_note_refresh_preserves_attached_explicit_claims():
    memory = WorkingMemory()
    memory.add(
        owner_id="owner", conversation_id="conversation", content="status note",
        claims=[{"claim_key": "service.status", "claim_value": "degraded",
                 "text": "Explicit operator observation."}],
    )
    memory.add(owner_id="owner", conversation_id="conversation", content=" status   note ")
    claims = memory.context_claims(owner_id="owner", conversation_id="conversation")
    assert len(claims) == 1
    assert claims[0]["claim_value"] == "degraded"
    assert claims[0]["source_record_id"].startswith("working-memory:")
    assert claims[0]["source_sequence"] == 2




def test_context_result_only_returns_claims_for_records_admitted_to_rendered_context():
    memory = WorkingMemory(max_entry_chars=2000, max_scope_chars=4000)
    memory.add(
        owner_id="owner", conversation_id="conversation",
        content="deployment region is London",
        claims=[{"claim_key": "deployment.region", "claim_value": "London",
                 "text": "Explicitly recorded deployment region."}],
    )
    memory.add(
        owner_id="owner", conversation_id="conversation",
        content="x" * 1200,
        claims=[{"claim_key": "unrelated.secret", "claim_value": "excluded",
                 "text": "This claim must not outlive its excluded source record."}],
    )

    result = memory.context_result(
        owner_id="owner", conversation_id="conversation",
        query="deployment", max_chars=650,
    )

    assert result is not None
    records = json.loads(result.rendered_text.split("\\n", 1)[1])
    admitted_ids = {record["source_record_id"] for record in records}
    assert len(admitted_ids) == 1
    assert "deployment region is London" in result.rendered_text
    assert len(result.claims) == 1
    assert result.claims[0]["claim_key"] == "deployment.region"
    assert result.claims[0]["source_record_id"] in admitted_ids
    assert result.claims[0]["source_sequence"] == records[0]["source_sequence"]


def test_context_result_omits_claims_when_no_source_record_fits_budget():
    memory = WorkingMemory(max_entry_chars=2000, max_scope_chars=4000)
    memory.add(
        owner_id="owner", conversation_id="conversation",
        content="x" * 1500,
        claims=[{"claim_key": "large.note", "claim_value": "present",
                 "text": "Claim from a note that cannot fit."}],
    )

    result = memory.context_result(
        owner_id="owner", conversation_id="conversation", max_chars=500,
    )

    assert result is None
