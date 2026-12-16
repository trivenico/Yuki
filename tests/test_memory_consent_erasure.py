from companion.memory import MemoryConsentStore


def test_delete_owner_removes_only_that_consent_record(tmp_path):
    store = MemoryConsentStore(tmp_path / "memory-consent.json")
    store.set_enabled("owner-a", True)
    store.set_enabled("owner-b", True)

    assert store.delete_owner("owner-a") is True
    assert store.is_enabled("owner-a") is False
    assert store.is_enabled("owner-b") is True
    assert store.delete_owner("owner-a") is False
