import pytest

from core.working_memory import WorkingMemory


def test_working_memory_bounds_number_of_scopes_with_lru_eviction():
    memory = WorkingMemory(max_scopes=2)
    memory.add(owner_id="owner", conversation_id="one", content="first")
    memory.add(owner_id="owner", conversation_id="two", content="second")

    # Reading a scope makes it recently used.
    assert memory.read(owner_id="owner", conversation_id="one") == [{"content": "first"}]
    memory.add(owner_id="owner", conversation_id="three", content="third")

    assert memory.read(owner_id="owner", conversation_id="one") == [{"content": "first"}]
    assert memory.read(owner_id="owner", conversation_id="two") == []
    assert memory.read(owner_id="owner", conversation_id="three") == [{"content": "third"}]


def test_expired_abandoned_scopes_are_swept_on_next_write():
    now = [100.0]
    memory = WorkingMemory(ttl_seconds=30, max_scopes=2, clock=lambda: now[0])
    memory.add(owner_id="owner", conversation_id="old", content="temporary")
    now[0] += 31

    # The next operation sweeps all expired scopes, not just its own scope.
    memory.add(owner_id="owner", conversation_id="new", content="fresh")
    assert memory.read(owner_id="owner", conversation_id="old") == []
    assert memory.read(owner_id="owner", conversation_id="new") == [{"content": "fresh"}]


def test_working_memory_rejects_invalid_scope_limit():
    with pytest.raises(ValueError):
        WorkingMemory(max_scopes=0)
