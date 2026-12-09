import json

from core.working_memory import WorkingMemory


class Clock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value


def test_working_memory_context_exposes_remaining_ttl_and_lifecycle():
    clock = Clock()
    memory = WorkingMemory(ttl_seconds=300, clock=clock)
    memory.add(
        owner_id="owner-1", conversation_id="conversation-1",
        content="The context lifecycle must expose expiration.",
    )
    clock.value += 42.0
    rendered = memory.render_context(
        owner_id="owner-1", conversation_id="conversation-1",
        query="context lifecycle expiration", max_chars=2000,
    )
    assert rendered is not None
    record = json.loads(rendered.splitlines()[1])[0]
    assert record["lifecycle"] == {
        "kind": "ephemeral_ttl",
        "expires_in_seconds": 258,
        "freshness": "not_inferred",
        "interpretation": "remaining_ttl_is_retention_not_truth",
    }
    assert record["source"] == "working_memory"


def test_expired_working_memory_is_not_rendered_or_retrieved():
    clock = Clock()
    memory = WorkingMemory(ttl_seconds=30, clock=clock)
    memory.add(
        owner_id="owner-1", conversation_id="conversation-1",
        content="This note will expire before retrieval.",
    )
    clock.value += 30.0
    assert memory.read(owner_id="owner-1", conversation_id="conversation-1") == []
    assert memory.render_context(
        owner_id="owner-1", conversation_id="conversation-1",
        query="expire retrieval", max_chars=2000,
    ) is None


def test_working_memory_lifecycle_metadata_respects_task_scope():
    memory = WorkingMemory()
    memory.add(
        owner_id="owner-1", conversation_id="conversation-1", task_id="task-1",
        content="Task scoped notes remain task scoped.",
    )
    rendered = memory.render_context(
        owner_id="owner-1", conversation_id="conversation-1", task_id="task-1",
        query="task scoped notes", max_chars=2000,
    )
    assert rendered is not None
    record = json.loads(rendered.splitlines()[1])[0]
    assert record["scope"] == "task"
    assert record["lifecycle"]["kind"] == "ephemeral_ttl"
    assert record["lifecycle"]["expires_in_seconds"] > 0
    assert record["lifecycle"]["freshness"] == "not_inferred"
    assert memory.read(owner_id="owner-1", conversation_id="conversation-1") == []

def test_clear_owner_rejects_noncanonical_owner_identifiers():
    import pytest

    memory = WorkingMemory()
    memory.add(
        owner_id="owner-1", conversation_id="conversation-1",
        content="Owner-scoped note must not be cleared through an alias.",
    )
    for invalid_owner in (" owner-1", "owner-1 ", "owner-1\\n", "owner-1\\x7f", ""):
        with pytest.raises(ValueError):
            memory.clear_owner(owner_id=invalid_owner)
    assert memory.read(owner_id="owner-1", conversation_id="conversation-1")


def test_clear_owner_clears_only_the_exact_canonical_owner():
    memory = WorkingMemory()
    memory.add(owner_id="owner-1", conversation_id="conversation-1", content="first owner note")
    memory.add(owner_id="owner-2", conversation_id="conversation-2", content="second owner note")
    assert memory.clear_owner(owner_id="owner-1") == 1
    assert memory.read(owner_id="owner-1", conversation_id="conversation-1") == []
    assert memory.read(owner_id="owner-2", conversation_id="conversation-2")
