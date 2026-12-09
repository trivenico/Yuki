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
