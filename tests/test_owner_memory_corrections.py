import tempfile
from pathlib import Path
from types import SimpleNamespace

from companion.memory import MemoryStore
from core.owner_memory_service import OwnerMemoryService, OwnerMemoryStoreAdapter


class _AdapterService:
    @staticmethod
    def _validate_owner_id(owner_id):
        if not isinstance(owner_id, str) or not owner_id:
            raise PermissionError("verified_authenticated_user_required")
        return owner_id

    def __init__(self, store):
        self.store = store

    def _store(self, owner_id):
        assert owner_id == "owner"
        return self.store


def test_encrypted_store_adapter_exposes_owner_correction(tmp_path):
    store = MemoryStore(Path(tmp_path) / "memory.json")
    saved = store.add("Old preference")
    adapter = OwnerMemoryStoreAdapter(_AdapterService(store), "owner")

    corrected = adapter.update(saved["id"], "Corrected preference", confidence=0.8)

    assert corrected["text"] == "Corrected preference"
    assert corrected["correction_history"][0]["previous_text"] == "Old preference"


def test_owner_memory_service_correction_uses_authenticated_owner_store(tmp_path):
    service = object.__new__(OwnerMemoryService)
    store = MemoryStore(Path(tmp_path) / "memory.json")
    saved = store.add("Old fact")
    service._owner_id = lambda user: "owner"
    service._store = lambda owner: store

    corrected = service.correct(
        SimpleNamespace(user_id="owner"), saved["id"], "Corrected fact",
    )

    assert corrected["text"] == "Corrected fact"
    assert corrected["provenance"] == "owner_corrected"
