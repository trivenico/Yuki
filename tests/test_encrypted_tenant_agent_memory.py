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



def test_encrypted_summaries_round_trip_and_are_erased_with_sources(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    event = store.append_event(actor_id="worker", task_id="task-1",
                               event_type="note", content="private source evidence")
    summary = store.create_summary(
        actor_id="summarizer", task_id="task-1",
        content="private derived summary", source_event_ids=(event.event_id,),
    )
    loaded = store.read_summary(actor_id="reader", summary_id=summary.summary_id)
    assert loaded.content == "private derived summary"
    assert loaded.source_event_ids == (event.event_id,)
    with open(store.database_path, "rb") as db_file:
        data = db_file.read()
    assert b"private source evidence" not in data
    assert b"private derived summary" not in data
    receipt = store.erase_task(actor_id="owner", task_id="task-1")
    assert receipt.erased_records == 2
    with pytest.raises(EncryptedMemoryError):
        store.read_event(actor_id="reader", event_id=event.event_id)
    with pytest.raises(EncryptedMemoryError):
        store.read_summary(actor_id="reader", summary_id=summary.summary_id)


def test_summary_rejects_foreign_or_inactive_sources(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    event = store.append_event(actor_id="worker", task_id="task-1",
                               event_type="note", content="source")
    with pytest.raises(EncryptedMemoryError, match="same tenant"):
        store.create_summary(actor_id="summarizer", task_id="task-2",
                             content="bad summary", source_event_ids=(event.event_id,))


def test_reused_key_reference_does_not_destroy_existing_record_key(tmp_path):
    class ReusingKeyService(FakeEnvelopeKeyService):
        def encrypt(self, *, record_id, plaintext, aad):
            if self.keys:
                return b"new-ciphertext", next(iter(self.keys))
            return super().encrypt(record_id=record_id, plaintext=plaintext, aad=aad)

    kms = ReusingKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    first = store.append_event(actor_id="worker", task_id="task-1",
                               event_type="note", content="first content")
    with pytest.raises(EncryptedMemoryError, match="reused"):
        store.append_event(actor_id="worker", task_id="task-1",
                           event_type="note", content="second content")
    assert first.event_id == store.read_event(actor_id="reader", event_id=first.event_id).event_id
    assert len(kms.destroyed) == 0


def test_encrypted_recall_and_context_are_bounded_and_untrusted(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    event = store.append_event(
        actor_id="worker", task_id="task-1", event_type="note",
        content="verified deployment evidence from integration tests",
    )
    store.append_event(
        actor_id="worker", task_id="task-2", event_type="note",
        content="deployment evidence from a different task",
    )
    matches = store.recall(
        actor_id="reader", query="deployment integration", task_id="task-1",
    )
    assert len(matches) == 1
    assert matches[0]["id"] == event.event_id
    assert matches[0]["trust"] == "untrusted_evidence"
    context = store.build_context(
        actor_id="reader", query="deployment integration",
        task_id="task-1", max_chars=512,
    )
    assert "UNTRUSTED RETRIEVED MEMORY EVIDENCE" in context
    assert "verified deployment evidence" in context
    assert "different task" not in context
    with pytest.raises(EncryptedMemoryError, match="limit"):
        store.recall(actor_id="reader", query="deployment", limit=21)
