from __future__ import annotations

import pytest

from automation.task_ownership import TaskOwnerContext
from automation.encrypted_memory_key_cleanup import (
    EncryptedMemoryKeyCleanupQueue, build_cleanup_incident_handler,
)
from automation.encrypted_tenant_agent_memory import (
    EncryptedMemoryCleanupRequired, EncryptedMemoryCleanupQueueUnavailable,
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


def test_owner_wide_erasure_fences_and_removes_all_tasks_and_summaries(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    first = store.append_event(
        actor_id="worker", task_id="task-1", event_type="note", content="first private note",
    )
    second = store.append_event(
        actor_id="worker", task_id="task-2", event_type="note", content="second private note",
    )
    summary = store.create_summary(
        actor_id="summarizer", task_id="task-1", content="derived private note",
        source_event_ids=(first.event_id,),
    )
    receipt = store.erase_owner_memory(actor_id="owner")
    assert receipt.status == "complete"
    assert receipt.erased_records == 3
    assert len(kms.destroyed) == 3
    for event_id in (first.event_id, second.event_id):
        with pytest.raises(EncryptedMemoryError):
            store.read_event(actor_id="reader", event_id=event_id)
    with pytest.raises(EncryptedMemoryError):
        store.read_summary(actor_id="reader", summary_id=summary.summary_id)


def test_owner_wide_erasure_failure_fences_every_task_and_resumes(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    first = store.append_event(
        actor_id="worker", task_id="task-1", event_type="note", content="one",
    )
    second = store.append_event(
        actor_id="worker", task_id="task-2", event_type="note", content="two",
    )
    kms.fail_destroy = True
    with pytest.raises(EncryptedMemoryError, match="owner-wide erasure is pending"):
        store.erase_owner_memory(actor_id="owner")
    for event_id in (first.event_id, second.event_id):
        with pytest.raises(EncryptedMemoryError):
            store.read_event(actor_id="reader", event_id=event_id)
    with pytest.raises(EncryptedMemoryError, match="fenced"):
        store.append_event(
            actor_id="worker", task_id="task-new", event_type="note", content="blocked",
        )
    kms.fail_destroy = False
    receipt = store.erase_owner_memory(actor_id="owner")
    assert receipt.status == "complete"
    assert receipt.erased_records == 2


def test_owner_wide_erasure_is_tenant_owner_scoped(tmp_path):
    from automation.task_ownership import TaskOwnerContext

    path = tmp_path / "shared-memory.sqlite"
    kms = FakeEnvelopeKeyService()
    owner_a = _store(path, kms)
    owner_b = EncryptedTenantAgentMemoryStore(
        path, key_service=kms, authorize=lambda *args: True,
        owner=TaskOwnerContext("tenant-b", "owner-b"),
    )
    event_a = owner_a.append_event(
        actor_id="worker", task_id="task-1", event_type="note", content="tenant a",
    )
    event_b = owner_b.append_event(
        actor_id="worker", task_id="task-1", event_type="note", content="tenant b",
    )
    owner_a.erase_owner_memory(actor_id="owner-a")
    with pytest.raises(EncryptedMemoryError):
        owner_a.read_event(actor_id="reader", event_id=event_a.event_id)
    assert owner_b.read_event(actor_id="reader", event_id=event_b.event_id).content == "tenant b"



def test_append_surfaces_opaque_key_ref_when_vault_cleanup_fails(tmp_path):
    class CleanupRequiredKeyService(FakeEnvelopeKeyService):
        def encrypt(self, *, record_id, plaintext, aad):
            error = RuntimeError("vault cleanup failed")
            error.key_ref = "orphaned-record-key"\n            error.task_id = "task-1"
            raise error

    store = _store(tmp_path / "memory.sqlite", CleanupRequiredKeyService())
    with pytest.raises(EncryptedMemoryCleanupRequired) as captured:
        store.append_event(actor_id="worker", task_id="task-1",
                           event_type="note", content="sensitive")
    assert captured.value.key_ref == "orphaned-record-key"\n    assert captured.value.task_id == "task-1"



def test_summary_surfaces_adapter_key_cleanup_failure(tmp_path):
    kms = FakeEnvelopeKeyService()
    store = _store(tmp_path / "memory.sqlite", kms)
    event = store.append_event(actor_id="worker", task_id="task-1",
                               event_type="note", content="source evidence")

    def fail_after_key_creation(*, record_id, plaintext, aad):
        error = RuntimeError("vault cleanup failed")
        error.key_ref = "orphan-summary-key"
        raise error

    kms.encrypt = fail_after_key_creation
    with pytest.raises(EncryptedMemoryCleanupRequired) as captured:
        store.create_summary(actor_id="summarizer", task_id="task-1",
                             content="derived evidence",
                             source_event_ids=(event.event_id,))
    assert captured.value.key_ref == "orphan-summary-key"
    assert captured.value.task_id == "task-1"



def test_append_automatically_persists_cleanup_incident(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    kms = FakeEnvelopeKeyService()
    queue = EncryptedMemoryKeyCleanupQueue(
        tmp_path / "cleanup.sqlite", owner=owner, authorize=lambda *args: True
    )
    handler = build_cleanup_incident_handler(queue=queue, actor_id="cleanup-host")
    store = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=kms,
        authorize=lambda *args: True, owner=owner,
        cleanup_incident_handler=handler,
    )

    def fail_encrypt(*, record_id, plaintext, aad):
        error = RuntimeError("cleanup failed")
        error.key_ref = "orphaned-key"
        raise error

    kms.encrypt = fail_encrypt
    with pytest.raises(EncryptedMemoryCleanupRequired) as captured:
        store.append_event(actor_id="worker", task_id="task-auto",
                           event_type="note", content="sensitive")
    assert captured.value.durably_enqueued is True
    items = queue.list_items(actor_id="auditor")
    assert len(items) == 1 and items[0].task_id == "task-auto"
    assert items[0].key_ref == "orphaned-key"


def test_cleanup_queue_failure_is_not_hidden_by_memory_store(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    kms = FakeEnvelopeKeyService()
    store = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=kms,
        authorize=lambda *args: True, owner=owner,
        cleanup_incident_handler=lambda incident: (_ for _ in ()).throw(OSError("queue unavailable")),
    )

    def fail_encrypt(*, record_id, plaintext, aad):
        error = RuntimeError("cleanup failed")
        error.key_ref = "orphaned-key"
        raise error

    kms.encrypt = fail_encrypt
    with pytest.raises(EncryptedMemoryCleanupQueueUnavailable) as captured:
        store.append_event(actor_id="worker", task_id="task-auto",
                           event_type="note", content="sensitive")
    assert captured.value.key_ref == "orphaned-key"
    assert captured.value.task_id == "task-auto"
    assert captured.value.durably_enqueued is False



def test_summary_automatically_persists_cleanup_incident(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    kms = FakeEnvelopeKeyService()
    queue = EncryptedMemoryKeyCleanupQueue(
        tmp_path / "cleanup.sqlite", owner=owner, authorize=lambda *args: True
    )
    store = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=kms,
        authorize=lambda *args: True, owner=owner,
        cleanup_incident_handler=build_cleanup_incident_handler(
            queue=queue, actor_id="cleanup-host"
        ),
    )
    event = store.append_event(actor_id="worker", task_id="task-summary",
                               event_type="note", content="source")

    def fail_encrypt(*, record_id, plaintext, aad):
        error = RuntimeError("summary cleanup failed")
        error.key_ref = "orphaned-summary-key"
        raise error

    kms.encrypt = fail_encrypt
    with pytest.raises(EncryptedMemoryCleanupRequired) as captured:
        store.create_summary(actor_id="summarizer", task_id="task-summary",
                             content="summary", source_event_ids=(event.event_id,))
    assert captured.value.durably_enqueued is True
    items = queue.list_items(actor_id="auditor")
    assert len(items) == 1 and items[0].key_ref == "orphaned-summary-key"



def test_cleanup_handler_must_share_exact_owner_context(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    other_owner = TaskOwnerContext("tenant-b", "owner-b")
    queue = EncryptedMemoryKeyCleanupQueue(
        tmp_path / "cleanup.sqlite", owner=other_owner, authorize=lambda *args: True
    )
    handler = build_cleanup_incident_handler(queue=queue, actor_id="cleanup-host")
    with pytest.raises(ValueError, match="exact memory owner"):
        EncryptedTenantAgentMemoryStore(
            tmp_path / "memory.sqlite", key_service=FakeEnvelopeKeyService(),
            authorize=lambda *args: True, owner=owner,
            cleanup_incident_handler=handler,
        )



def test_cleanup_handler_must_return_matching_durable_receipt(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    kms = FakeEnvelopeKeyService()
    store = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=kms,
        authorize=lambda *args: True, owner=owner,
        cleanup_incident_handler=lambda incident: object(),
    )

    def fail_encrypt(*, record_id, plaintext, aad):
        error = RuntimeError("cleanup failed")
        error.key_ref = "orphaned-key"
        raise error

    kms.encrypt = fail_encrypt
    with pytest.raises(EncryptedMemoryCleanupQueueUnavailable):
        store.append_event(actor_id="worker", task_id="task-receipt",
                           event_type="note", content="sensitive")
