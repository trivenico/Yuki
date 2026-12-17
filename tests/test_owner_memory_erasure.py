from __future__ import annotations

import hashlib

import pytest

from core.owner_memory_service import OwnerMemoryService


class Consent:
    def __init__(self):
        self.enabled = {}

    def is_enabled(self, owner_id):
        return self.enabled.get(owner_id, False)

    def set_enabled(self, owner_id, enabled):
        self.enabled[owner_id] = enabled

    def delete_owner(self, owner_id):
        return self.enabled.pop(owner_id, None) is not None


class Keyring:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.fail_delete = False

    def get_password(self, service, account):
        return self.values.get((service, account))

    def delete_password(self, service, account):
        if self.fail_delete:
            raise RuntimeError("simulated keyring failure")
        self.values.pop((service, account), None)


def _service(tmp_path, owner="owner-a", *, fence_verifier=lambda owner_id: True):
    digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
    keyring = Keyring({("yuki-companion-memory", "owner-" + digest): "encoded-key"})
    consent = Consent()
    consent.set_enabled(owner, True)
    service = OwnerMemoryService(
        tmp_path / "owner-memory",
        consent,
        keyring_module=keyring,
        owner_fence_verifier=fence_verifier,
    )
    return service, consent, keyring, digest


def test_delete_owner_requires_verified_work_fence_and_does_not_mutate(tmp_path):
    service, consent, keyring, digest = _service(tmp_path, fence_verifier=lambda owner_id: False)
    namespace = service.root / digest
    namespace.mkdir()
    (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")

    with pytest.raises(PermissionError, match="active_work_fence"):
        service.delete_owner("owner-a")

    assert consent.is_enabled("owner-a") is True
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) == "encoded-key"
    assert (namespace / "memory.enc.json").exists()



def test_delete_owner_fails_closed_without_trusted_fence_verifier(tmp_path):
    owner = "owner-a"
    digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
    keyring = Keyring({("yuki-companion-memory", "owner-" + digest): "encoded-key"})
    consent = Consent()
    consent.set_enabled(owner, True)
    service = OwnerMemoryService(
        tmp_path / "owner-memory",
        consent,
        keyring_module=keyring,
    )
    namespace = service.root / digest
    namespace.mkdir()
    memory_file = namespace / "memory.enc.json"
    memory_file.write_text("ciphertext", encoding="utf-8")

    with pytest.raises(PermissionError, match="fence_verifier_unavailable"):
        service.delete_owner(owner)

    assert consent.is_enabled(owner) is True
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) == "encoded-key"
    assert memory_file.read_text(encoding="utf-8") == "ciphertext"



def test_delete_owner_rejects_non_boolean_truthy_fence_result(tmp_path):
    service, consent, keyring, digest = _service(
        tmp_path, fence_verifier=lambda owner_id: 1,
    )
    namespace = service.root / digest
    namespace.mkdir()
    memory_file = namespace / "memory.enc.json"
    memory_file.write_text("ciphertext", encoding="utf-8")

    with pytest.raises(PermissionError, match="verified_active_work_fence"):
        service.delete_owner("owner-a")

    assert consent.is_enabled("owner-a") is True
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) == "encoded-key"
    assert memory_file.read_text(encoding="utf-8") == "ciphertext"


def test_delete_owner_wraps_fence_verifier_failure_without_mutation(tmp_path):
    def fail_verification(owner_id):
        raise RuntimeError("coordinator unavailable")

    service, consent, keyring, digest = _service(
        tmp_path, fence_verifier=fail_verification,
    )
    namespace = service.root / digest
    namespace.mkdir()
    memory_file = namespace / "memory.enc.json"
    memory_file.write_text("ciphertext", encoding="utf-8")

    with pytest.raises(PermissionError, match="verification_failed"):
        service.delete_owner("owner-a")

    assert consent.is_enabled("owner-a") is True
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) == "encoded-key"
    assert memory_file.read_text(encoding="utf-8") == "ciphertext"



def test_delete_owner_removes_only_target_namespace_and_key(tmp_path):
    service, consent, keyring, digest = _service(tmp_path)
    namespace = service.root / digest
    namespace.mkdir()
    (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")
    (namespace / "memory.json").write_text("legacy plaintext", encoding="utf-8")

    other_digest = hashlib.sha256(b"owner-b").hexdigest()
    other_namespace = service.root / other_digest
    other_namespace.mkdir()
    (other_namespace / "memory.enc.json").write_text("other ciphertext", encoding="utf-8")
    shared_legacy = service.root.parent / "yuki_memory.json"
    shared_legacy.write_text("unassigned legacy data", encoding="utf-8")

    result = service.delete_owner("owner-a")

    assert result == {
        "consent_disabled": True,
        "key_deleted_or_absent": True,
        "files_unlinked": 2,
        "namespace_removed": True,
    }
    assert consent.is_enabled("owner-a") is False
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) is None
    assert not namespace.exists()
    assert (other_namespace / "memory.enc.json").exists()
    assert shared_legacy.read_text(encoding="utf-8") == "unassigned legacy data"

    # Repeated erasure is safe and reports that no additional files were removed.
    second = service.delete_owner("owner-a")
    assert second == {
        "consent_disabled": True,
        "key_deleted_or_absent": True,
        "files_unlinked": 0,
        "namespace_removed": True,
    }


def test_delete_owner_preflights_unknown_files_before_key_deletion(tmp_path):
    service, consent, keyring, digest = _service(tmp_path)
    namespace = service.root / digest
    namespace.mkdir()
    (namespace / "unexpected.db").write_text("preserve", encoding="utf-8")

    with pytest.raises(RuntimeError, match="unmanaged_files"):
        service.delete_owner("owner-a", owner_fenced=True)

    # A rejected preflight must not partially mutate owner consent.
    assert consent.is_enabled("owner-a") is True
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) == "encoded-key"
    assert (namespace / "unexpected.db").exists()


def test_delete_owner_stops_if_keyring_deletion_fails(tmp_path):
    service, consent, keyring, digest = _service(tmp_path)
    namespace = service.root / digest
    namespace.mkdir()
    memory_file = namespace / "memory.enc.json"
    memory_file.write_text("ciphertext", encoding="utf-8")
    keyring.fail_delete = True

    with pytest.raises(RuntimeError, match="key_deletion_failed"):
        service.delete_owner("owner-a", owner_fenced=True)

    assert consent.is_enabled("owner-a") is False
    assert memory_file.exists()
