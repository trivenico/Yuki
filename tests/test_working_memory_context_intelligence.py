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
    assert json.loads(payload) == [
        {"content": "newer note"},
        {"content": "older note"},
    ]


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
