from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path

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


class OwnerMemoryErasureDescriptorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.owner = "owner-a"
        self.digest = hashlib.sha256(self.owner.encode("utf-8")).hexdigest()
        self.keyring = _Keyring({
            ("yuki-companion-memory", "owner-" + self.digest): "encoded-key",
        })
        self.consent = _Consent()
        self.consent.set_enabled(self.owner, True)
        self.service = OwnerMemoryService(
            self.root / "owner-memory",
            self.consent,
            keyring_module=self.keyring,
            work_fence_store=_WorkFence(),
        )

    @unittest.skipUnless(os.name == "posix", "POSIX directory-descriptor behavior")
    def test_erasure_stays_on_pinned_namespace_after_path_swap(self):
        outside = self.root / "outside"
        outside.mkdir()
        protected = outside / "protected.txt"
        protected.write_text("must remain", encoding="utf-8")
        namespace = self.service.root / self.digest
        namespace.mkdir(mode=0o700)
        (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")
        moved = self.service.root / (self.digest + ".pinned")

        def swap_namespace():
            namespace.rename(moved)
            namespace.mkdir(mode=0o700)
            (namespace / "memory.enc.json").symlink_to(protected)

        self.service.work_fence_store.callback = swap_namespace
        result = self.service.delete_owner(self.owner, request_id="erase-1")

        self.assertEqual(result["files_unlinked"], 1)
        self.assertFalse(result["namespace_removed"])
        self.assertTrue(result["tombstone_persisted"])
        self.assertEqual(protected.read_text(encoding="utf-8"), "must remain")
        self.assertTrue((namespace / "memory.enc.json").is_symlink())
        self.assertFalse((moved / "memory.enc.json").exists())
        self.assertFalse(self.consent.is_enabled(self.owner))
        self.assertIsNone(self.keyring.get_password(
            "yuki-companion-memory", "owner-" + self.digest,
        ))

    @unittest.skipUnless(os.name == "posix", "POSIX directory-descriptor behavior")
    def test_unknown_file_is_rejected_before_fence_or_mutation(self):
        callback_calls = []
        self.service.work_fence_store.callback = lambda: callback_calls.append(True)
        namespace = self.service.root / self.digest
        namespace.mkdir(mode=0o700)
        unexpected = namespace / "unexpected.db"
        unexpected.write_text("preserve", encoding="utf-8")

        with self.assertRaisesRegex(RuntimeError, "unmanaged_files"):
            self.service.delete_owner(self.owner, request_id="erase-2")

        self.assertEqual(callback_calls, [])
        self.assertTrue(self.consent.is_enabled(self.owner))
        self.assertEqual(
            self.keyring.get_password("yuki-companion-memory", "owner-" + self.digest),
            "encoded-key",
        )
        self.assertEqual(unexpected.read_text(encoding="utf-8"), "preserve")


if __name__ == "__main__":
    unittest.main()
