from __future__ import annotations

import pytest

from automation.aesgcm_envelope_key_service import AESGCMEnvelopeKeyService, EnvelopeKeyCleanupError


pytest.importorskip("cryptography")


class FakePerRecordVault:
    def __init__(self):
        self.keys = {}
        self.destroyed = set()

    def create_key(self, *, record_id):
        import secrets
        key_ref = "record-key-" + record_id
        key = secrets.token_bytes(32)
        if key_ref in self.keys:
            raise RuntimeError("key reference collision")
        self.keys[key_ref] = key
        return key_ref, key

    def get_key(self, *, key_ref):
        if key_ref in self.destroyed or key_ref not in self.keys:
            raise KeyError("key is revoked or unavailable")
        return self.keys[key_ref]

    def destroy_key(self, *, key_ref):
        self.destroyed.add(key_ref)
        self.keys.pop(key_ref, None)


def test_aes_gcm_round_trip_authenticates_aad_and_ciphertext():
    vault = FakePerRecordVault()
    service = AESGCMEnvelopeKeyService(vault)
    ciphertext, key_ref = service.encrypt(
        record_id="event-1", plaintext=b"private evidence", aad=b"tenant:owner:task",
    )
    assert service.decrypt(
        key_ref=key_ref, ciphertext=ciphertext, aad=b"tenant:owner:task",
    ) == b"private evidence"
    with pytest.raises(Exception):
        service.decrypt(key_ref=key_ref, ciphertext=ciphertext, aad=b"other-tenant")
    damaged = ciphertext[:-1] + bytes([ciphertext[-1] ^ 1])
    with pytest.raises(Exception):
        service.decrypt(key_ref=key_ref, ciphertext=damaged, aad=b"tenant:owner:task")


def test_aes_gcm_destroy_revokes_record_key():
    vault = FakePerRecordVault()
    service = AESGCMEnvelopeKeyService(vault)
    ciphertext, key_ref = service.encrypt(
        record_id="event-2", plaintext=b"erase me", aad=b"scope",
    )
    service.destroy(key_ref=key_ref)
    service.destroy(key_ref=key_ref)  # idempotent vault contract
    with pytest.raises(KeyError):
        service.decrypt(key_ref=key_ref, ciphertext=ciphertext, aad=b"scope")


def test_aes_gcm_rejects_invalid_key_and_truncated_ciphertext():
    class BadVault(FakePerRecordVault):
        def create_key(self, *, record_id):
            ref, _ = super().create_key(record_id=record_id)
            self.keys[ref] = b"short"
            return ref, b"short"

    vault = BadVault()
    service = AESGCMEnvelopeKeyService(vault)
    with pytest.raises(ValueError, match="32 bytes"):
        service.encrypt(record_id="event-3", plaintext=b"data", aad=b"scope")
    assert vault.destroyed == {"record-key-event-3"}
    with pytest.raises(ValueError, match="truncated"):
        service.decrypt(key_ref="record-key-event-3", ciphertext=b"tiny", aad=b"scope")


def test_aes_gcm_requires_bounded_aad_and_valid_key_reference():
    service = AESGCMEnvelopeKeyService(FakePerRecordVault())
    with pytest.raises(ValueError, match="AAD"):
        service.encrypt(record_id="event-4", plaintext=b"data", aad=b"x" * 4097)
    with pytest.raises(ValueError, match="key_ref"):
        service.destroy(key_ref="invalid key reference")


def test_aes_gcm_service_integrates_with_encrypted_tenant_memory_store(tmp_path):
    from automation.encrypted_tenant_agent_memory import EncryptedTenantAgentMemoryStore
    from automation.task_ownership import TaskOwnerContext

    vault = FakePerRecordVault()
    service = AESGCMEnvelopeKeyService(vault)
    store = EncryptedTenantAgentMemoryStore(
        tmp_path / "aes-memory.sqlite", key_service=service,
        authorize=lambda *args: True,
        owner=TaskOwnerContext("tenant-a", "owner-a"),
    )
    event = store.append_event(
        actor_id="worker", task_id="task-a", event_type="note",
        content="AES-GCM protected task evidence",
    )
    assert store.read_event(actor_id="reader", event_id=event.event_id).content == (
        "AES-GCM protected task evidence"
    )
    receipt = store.erase_task(actor_id="owner", task_id="task-a")
    assert receipt.status == "complete"
    assert len(vault.destroyed) == 1
    with pytest.raises(Exception):
        store.read_event(actor_id="reader", event_id=event.event_id)



def test_aes_gcm_surfaces_key_cleanup_failure_for_operator_reconciliation():
    class CleanupFailureVault(FakePerRecordVault):
        def destroy_key(self, *, key_ref):
            raise RuntimeError("vault unavailable")

    service = AESGCMEnvelopeKeyService(CleanupFailureVault())
    with pytest.raises(EnvelopeKeyCleanupError) as captured:
        service.encrypt(record_id="event-cleanup", plaintext=b"data", aad=b"scope")
    assert captured.value.key_ref == "record-key-event-cleanup"
