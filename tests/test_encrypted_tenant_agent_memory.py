from __future__ import annotations

import pytest

from automation.task_ownership import TaskOwnerContext
from automation.encrypted_tenant_agent_memory import (
    EncryptedMemoryError, EncryptedTenantAgentMemoryStore,
)


class FakeEnvelopeKeyService:
    def __init__(self):
        self.keys = {}
        self.destroyed = set()
        self.fail_destroy = False

    def encrypt(self, *, record_id, plaintext, aad):
        key_ref = "key-" + record_id
        key = record_id.encode("ascii")
        self.keys[key_ref] = key
        ciphertext = bytes(a ^ key[i % len(key)] for i, a in enumerate(plaintext))
        return ciphertext, key_ref

    def decrypt(self, *, key_ref, ciphertext, aad):
        if key_ref in self.destroyed or key_ref not in self.keys:
            raise ValueError("key unavailable")
        key = self.keys[key_ref]
        return bytes(a ^ key[i % len(key)] for i, a in enumerate(ciphertext))

    def destroy(self, *, key_ref):
        if self.fail_destroy:
            raise RuntimeError("KMS unavailable")
        self.destroyed.add(key_ref)
        self.keys.pop(key_ref, None)


def _store(path, kms=None, authorize=lambda *args: True):
    return EncryptedTenantAgentMemoryStore(
        path, key_service=kms or FakeEnvelopeKeyService(), authorize=authorize,
        owner=TaskOwnerContext("tenant-a", "owner-a"),
    )


def test_encrypted_memory_round_trip_and_no_plaintext_in_database(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    event = store.append_event(actor_id="worker", task_id="task-1",
                               event_type="note", content="confidential evidence")
    assert store.read_event(actor_id="reader", event_id=event.event_id).content == "confidential evidence"
    with open(store.database_path, "rb") as db_file:
        assert b"confidential evidence" not in db_file.read()


def test_erasure_revokes_keys_and_removes_ciphertext(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    event = store.append_event(actor_id="worker", task_id="task-1",
                               event_type="note", content="erase this")
    receipt = store.erase_task(actor_id="owner", task_id="task-1")
    assert receipt.status == "complete" and receipt.erased_records == 1
    with pytest.raises(EncryptedMemoryError):
        store.read_event(actor_id="reader", event_id=event.event_id)
    assert len(kms.destroyed) == 1


def test_partial_key_service_failure_fences_records_and_retry_completes(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    event = store.append_event(actor_id="worker", task_id="task-1",
                               event_type="note", content="erase on retry")
    kms.fail_destroy = True
    with pytest.raises(EncryptedMemoryError, match="pending"):
        store.erase_task(actor_id="owner", task_id="task-1")
    with pytest.raises(EncryptedMemoryError):
        store.read_event(actor_id="reader", event_id=event.event_id)
    kms.fail_destroy = False
    receipt = store.erase_task(actor_id="owner", task_id="task-1")
    assert receipt.status == "complete"


def test_authorization_fails_closed_and_is_tenant_scoped(tmp_path):
    store = _store(tmp_path / "memory.sqlite", authorize=lambda *args: False)
    with pytest.raises(PermissionError):
        store.append_event(actor_id="worker", task_id="task-1",
                           event_type="note", content="blocked")


def test_pending_erasure_fences_new_writes(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    event = store.append_event(actor_id="worker", task_id="task-1",
                               event_type="note", content="existing content")
    kms.fail_destroy = True
    with pytest.raises(EncryptedMemoryError, match="pending"):
        store.erase_task(actor_id="owner", task_id="task-1")
    with pytest.raises(EncryptedMemoryError, match="fenced"):
        store.append_event(actor_id="worker", task_id="task-1",
                           event_type="note", content="must not reappear")
    kms.fail_destroy = False
    receipt = store.erase_task(actor_id="owner", task_id="task-1")
    assert receipt.erased_records == 1
    with pytest.raises(EncryptedMemoryError):
        store.read_event(actor_id="reader", event_id=event.event_id)
