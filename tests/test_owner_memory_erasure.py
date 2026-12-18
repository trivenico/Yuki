from __future__ import annotations

import hashlib
import os
import stat
from types import SimpleNamespace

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


class ErasureCoordinator:
    def __init__(self, *, fence_status="fencing", fail_drain=False):
        self.fence_status = fence_status
        self.fail_drain = fail_drain
        self.events = []

    def acquire(self, owner, purpose, *, ttl_seconds):
        raise AssertionError("owner work must remain closed during erasure")

    def protect(self, lease):
        raise AssertionError("owner work must remain closed during erasure")

    def release(self, lease):
        return True

    def begin_fence(self, owner):
        self.events.append(("begin_fence", owner))
        return SimpleNamespace(owner_id=owner, generation=7, status=self.fence_status)

    def wait_for_drain(self, fence, *, timeout_seconds):
        self.events.append(("wait_for_drain", fence.generation, timeout_seconds))
        if self.fail_drain:
            raise TimeoutError("owner_operations_still_active")

    def mark_erased(self, fence):
        self.events.append(("mark_erased", fence.generation))
        return SimpleNamespace(owner_id=fence.owner_id, generation=fence.generation, status="erased")


def _service(tmp_path, owner="owner-a", *, fence_verifier=lambda owner_id: True,
             coordinator=None):
    digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
    keyring = Keyring({("yuki-companion-memory", "owner-" + digest): "encoded-key"})
    consent = Consent()
    consent.set_enabled(owner, True)
    service = OwnerMemoryService(
        tmp_path / "owner-memory",
        consent,
        keyring_module=keyring,
        owner_fence_verifier=fence_verifier,
        operation_coordinator=coordinator or ErasureCoordinator(),
    )
    return service, consent, keyring, digest


def test_delete_owner_uses_durable_coordinator_not_boolean_verifier(tmp_path):
    called = []
    service, consent, keyring, digest = _service(
        tmp_path, fence_verifier=lambda owner_id: called.append(owner_id) or False,
    )
    namespace = service.root / digest
    namespace.mkdir()
    (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")

    result = service.delete_owner("owner-a")

    assert result["key_deleted_or_absent"] is True
    assert called == []
    assert [event[0] for event in service.operation_coordinator.events] == [
        "begin_fence", "wait_for_drain", "mark_erased",
    ]
    assert consent.is_enabled("owner-a") is False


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
        operation_coordinator=None,
    )
    namespace = service.root / digest
    namespace.mkdir()
    memory_file = namespace / "memory.enc.json"
    memory_file.write_text("ciphertext", encoding="utf-8")

    with pytest.raises(PermissionError, match="durable_coordinator_unavailable"):
        service.delete_owner(owner)

    assert consent.is_enabled(owner) is True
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
        service.delete_owner("owner-a")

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
        service.delete_owner("owner-a")

    assert consent.is_enabled("owner-a") is False
    assert memory_file.exists()



def test_delete_owner_closes_admission_and_drains_before_key_destruction(tmp_path):
    coordinator = ErasureCoordinator()
    service, consent, keyring, digest = _service(tmp_path, coordinator=coordinator)
    namespace = service.root / digest
    namespace.mkdir()
    (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")

    result = service.delete_owner("owner-a")

    assert result["key_deleted_or_absent"] is True
    assert [event[0] for event in coordinator.events] == [
        "begin_fence", "wait_for_drain", "mark_erased",
    ]
    assert consent.is_enabled("owner-a") is False


def test_delete_owner_drain_timeout_preserves_memory_and_key(tmp_path):
    coordinator = ErasureCoordinator(fail_drain=True)
    service, consent, keyring, digest = _service(tmp_path, coordinator=coordinator)
    namespace = service.root / digest
    namespace.mkdir()
    memory_file = namespace / "memory.enc.json"
    memory_file.write_text("ciphertext", encoding="utf-8")

    with pytest.raises(PermissionError, match="fence_failed"):
        service.delete_owner("owner-a")

    assert consent.is_enabled("owner-a") is True
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) == "encoded-key"
    assert memory_file.read_text(encoding="utf-8") == "ciphertext"
    assert [event[0] for event in coordinator.events] == [
        "begin_fence", "wait_for_drain",
    ]


def test_delete_owner_retries_existing_erased_tombstone_without_reopening(tmp_path):
    coordinator = ErasureCoordinator(fence_status="erased")
    service, consent, keyring, digest = _service(tmp_path, coordinator=coordinator)
    namespace = service.root / digest
    namespace.mkdir()
    (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")

    result = service.delete_owner("owner-a")

    assert result["key_deleted_or_absent"] is True
    assert [event[0] for event in coordinator.events] == ["begin_fence"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory-descriptor behavior")
def test_delete_owner_cleanup_stays_on_pinned_namespace_after_path_swap(tmp_path):
    service, consent, keyring, digest = _service(tmp_path)
    namespace = service.root / digest
    namespace.mkdir()
    (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    protected = outside / "protected.txt"
    protected.write_text("must remain", encoding="utf-8")
    moved = service.root / (digest + ".pinned")

    coordinator = service.operation_coordinator
    original_begin = coordinator.begin_fence

    def swap_namespace(owner):
        # Simulate replacement of the pathname after preflight/open but before
        # cleanup. The cleanup must continue using the already-open directory.
        namespace.rename(moved)
        namespace.mkdir()
        (namespace / "memory.enc.json").symlink_to(protected)
        return original_begin(owner)

    coordinator.begin_fence = swap_namespace
    result = service.delete_owner("owner-a")

    assert result["files_unlinked"] == 1
    assert result["namespace_removed"] is False
    assert protected.read_text(encoding="utf-8") == "must remain"
    assert (namespace / "memory.enc.json").is_symlink()
    assert not (moved / "memory.enc.json").exists()
