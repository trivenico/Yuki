from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryConsentStore
from core.conversation_store import ConversationStore
from core.owner_memory_service import OwnerMemoryService


class FakeKeyring:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.fail_delete = False

    def get_password(self, service, account):
        return self.values.get((service, account))

    def delete_password(self, service, account):
        if self.fail_delete:
            raise RuntimeError("simulated_keyring_failure")
        self.values.pop((service, account), None)


class OwnerMemoryErasureTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        root = Path(self.tempdir.name)
        self.owner = "owner-a"
        self.request_id = "erasure-request-a"
        self.digest = hashlib.sha256(self.owner.encode("utf-8")).hexdigest()
        self.keyring = FakeKeyring({
            ("yuki-companion-memory", "owner-" + self.digest): "encoded-key",
        })
        self.consent = MemoryConsentStore(root / "memory-consent.json")
        self.consent.set_enabled(self.owner, True)
        self.fences = ConversationStore(root / "conversations.sqlite3")
        self.root = root / "owner-memory"
        self.service = OwnerMemoryService(
            self.root, self.consent, keyring_module=self.keyring,
            work_fence_store=self.fences,
        )

    def _fence(self, request_id=None):
        self.fences.fence_owner_work(
            owner_id=self.owner, request_id=request_id or self.request_id,
        )

    def _namespace(self):
        namespace = self.root / self.digest
        namespace.mkdir(mode=0o700, parents=True, exist_ok=True)
        if __import__("os").name == "posix":
            namespace.chmod(0o700)
        return namespace

    def test_delete_requires_exact_persisted_work_fence(self):
        namespace = self._namespace()
        memory = namespace / "memory.enc.json"
        memory.write_text("ciphertext", encoding="utf-8")
        with self.assertRaises(PermissionError):
            self.service.delete_owner(self.owner, request_id=self.request_id)
        self._fence("different-request")
        with self.assertRaises(PermissionError):
            self.service.delete_owner(self.owner, request_id=self.request_id)
        self.assertTrue(self.consent.is_enabled(self.owner))
        self.assertEqual(
            self.keyring.get_password("yuki-companion-memory", "owner-" + self.digest),
            "encoded-key",
        )
        self.assertTrue(memory.exists())

    def test_delete_is_owner_scoped_idempotent_and_blocks_recreation(self):
        self._fence()
        stale_context = self.service.context_for_owner(self.owner)
        namespace = self._namespace()
        (namespace / "memory.enc.json").write_text("ciphertext", encoding="utf-8")
        (namespace / "memory.json").write_text("legacy plaintext", encoding="utf-8")
        (namespace / "memory.enc.json.lock").write_text("", encoding="utf-8")
        other_digest = hashlib.sha256(b"owner-b").hexdigest()
        other = self.root / other_digest
        other.mkdir(mode=0o700)
        (other / "memory.enc.json").write_text("foreign", encoding="utf-8")

        result = self.service.delete_owner(self.owner, request_id=self.request_id)
        self.assertTrue(result["consent_disabled"])
        self.assertTrue(result["key_deleted_or_absent"])
        self.assertTrue(result["namespace_removed"])
        self.assertTrue(result["tombstone_persisted"])
        self.assertEqual(result["files_unlinked"], 3)
        self.assertTrue(result["evidence_ref"].endswith(self.request_id))
        self.assertFalse(self.consent.is_enabled(self.owner))
        self.assertFalse(namespace.exists())
        self.assertTrue((other / "memory.enc.json").exists())
        self.assertIsNone(
            self.keyring.get_password("yuki-companion-memory", "owner-" + self.digest)
        )
        with self.assertRaises(PermissionError):
            self.service.store_for_owner(self.owner).add("late stale write")
        self.assertEqual(
            self.service.context_for_owner(self.owner).context_entries(query="private"),
            [],
        )
        self.assertEqual(stale_context.context_entries(query="private"), [])
        from types import SimpleNamespace
        self.assertFalse(self.service.status(SimpleNamespace(user_id=self.owner))["enabled"])
        with self.assertRaises(PermissionError):
            self.service.set_enabled(SimpleNamespace(user_id=self.owner), True)

        peer_service = OwnerMemoryService(
            self.root, self.consent, keyring_module=self.keyring,
            work_fence_store=self.fences,
        )
        with self.assertRaises(PermissionError):
            peer_service.store_for_owner(self.owner).add("write from another process")

        replay = self.service.delete_owner(self.owner, request_id=self.request_id)
        self.assertEqual(replay["files_unlinked"], 0)
        self.assertTrue(replay["tombstone_persisted"])
        with self.assertRaises(PermissionError):
            self.service.delete_owner(self.owner, request_id="another-request")

    def test_unknown_files_block_before_tombstone_or_key_deletion(self):
        self._fence()
        namespace = self._namespace()
        unknown = namespace / "unexpected.db"
        unknown.write_text("preserve", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "unmanaged_files"):
            self.service.delete_owner(self.owner, request_id=self.request_id)
        self.assertTrue(self.consent.is_enabled(self.owner))
        self.assertEqual(
            self.keyring.get_password("yuki-companion-memory", "owner-" + self.digest),
            "encoded-key",
        )
        self.assertTrue(unknown.exists())
        self.assertFalse(self.service._is_erased(self.owner))

    def test_keyring_failure_leaves_tombstone_and_retry_completes(self):
        self._fence()
        namespace = self._namespace()
        memory = namespace / "memory.enc.json"
        memory.write_text("ciphertext", encoding="utf-8")
        self.keyring.fail_delete = True
        with self.assertRaisesRegex(RuntimeError, "key_deletion_failed"):
            self.service.delete_owner(self.owner, request_id=self.request_id)
        self.assertTrue(self.service._is_erased(self.owner))
        self.assertFalse(self.consent.is_enabled(self.owner))
        self.assertTrue(memory.exists())
        with self.assertRaises(PermissionError):
            self.service.store_for_owner(self.owner).add("must stay blocked")

        self.keyring.fail_delete = False
        result = self.service.delete_owner(self.owner, request_id=self.request_id)
        self.assertTrue(result["namespace_removed"])
        self.assertFalse(namespace.exists())


if __name__ == "__main__":
    unittest.main()
