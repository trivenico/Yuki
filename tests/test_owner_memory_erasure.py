from __future__ import annotations

import hashlib
import os

import pytest

from core.owner_memory_service import OwnerMemoryService


class _Consent:
    def __init__(self):
        self.enabled = {}

    def is_enabled(self, owner_id):
        return self.enabled.get(owner_id, False)

    def set_enabled(self, owner_id, enabled):
        self.enabled[owner_id] = enabled

    def delete_owner(self, owner_id):
        return self.enabled.pop(owner_id, None) is not None


class _Keyring:
    def __init__(self, values):
        self.values = dict(values)

    def get_password(self, service, account):
        return self.values.get((service, account))

    def delete_password(self, service, account):
        self.values.pop((service, account), None)


class _WorkFence:
    def __init__(self, callback=None):
        self.callback = callback

    def is_owner_work_fenced(self, *, owner_id, request_id):
        if self.callback:
            self.callback()
        return True


def _make_service(tmp_path, *, callback=None):
    owner = "owner-a"
    digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
    keyring = _Keyring({("yuki-companion-memory", "owner-" + digest): "encoded-key"})
    consent = _Consent()
    consent.set_enabled(owner, True)
    service = OwnerMemoryService(
        tmp_path / "owner-memory",
        consent,
        keyring_module=keyring,
        work_fence_store=_WorkFence(callback),
    )
    return service, consent, keyring, digest


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory-descriptor behavior")
def test_erasure_stays_on_pinned_namespace_after_path_swap(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    protected = outside / "protected.txt"
    protected.write_text("must remain", encoding="utf-8")
    state = {}

    def swap_namespace():
        namespace = state["namespace"]
        moved = state["moved"]
        namespace.rename(moved)
        namespace.mkdir(mode=0o700)
        (namespace / "memory.enc.json").symlink_to(protected)

    service, consent, keyring, digest = _make_service(tmp_path, callback=swap_namespace)
    namespace = service.root / digest
    namespace.mkdir(mode=0o700)
    (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")
    state["namespace"] = namespace
    state["moved"] = service.root / (digest + ".pinned")

    result = service.delete_owner("owner-a", request_id="erase-1")

    assert result["files_unlinked"] == 1
    assert result["namespace_removed"] is False
    assert result["tombstone_persisted"] is True
    assert protected.read_text(encoding="utf-8") == "must remain"
    assert (namespace / "memory.enc.json").is_symlink()
    assert not (state["moved"] / "memory.enc.json").exists()
    assert consent.is_enabled("owner-a") is False
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) is None


def test_unknown_namespace_file_is_rejected_before_fence_or_mutation(tmp_path):
    callback_calls = []
    service, consent, keyring, digest = _make_service(
        tmp_path, callback=lambda: callback_calls.append(True),
    )
    namespace = service.root / digest
    namespace.mkdir(mode=0o700)
    unexpected = namespace / "unexpected.db"
    unexpected.write_text("preserve", encoding="utf-8")

    with pytest.raises(RuntimeError, match="unmanaged_files"):
        service.delete_owner("owner-a", request_id="erase-2")

    assert callback_calls == []
    assert consent.is_enabled("owner-a") is True
    assert keyring.get_password("yuki-companion-memory", "owner-" + digest) == "encoded-key"
    assert unexpected.read_text(encoding="utf-8") == "preserve"
