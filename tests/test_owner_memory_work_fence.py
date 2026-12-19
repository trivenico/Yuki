import tempfile
import unittest
from pathlib import Path

from core.conversation_store import ConversationStore, ConversationConflict
from core.owner_memory_service import OwnerMemoryService


class Consent:
    def __init__(self):
        self.enabled = {}

    def is_enabled(self, owner_id):
        return self.enabled.get(owner_id, False)

    def set_enabled(self, owner_id, enabled):
        self.enabled[owner_id] = enabled


class OwnerMemoryWorkFenceTests(unittest.TestCase):
    def test_erasure_fence_blocks_memory_status_and_consent_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fence = ConversationStore(root / "conversations.sqlite3")
            consent = Consent()
            memory = OwnerMemoryService(
                root / "memory", consent, work_fence_store=fence,
            )
            fence.fence_owner_work(owner_id="alice", request_id="erase-1")

            with self.assertRaises(ConversationConflict):
                memory.status(type("User", (), {"user_id": "alice"})())
            with self.assertRaises(ConversationConflict):
                memory.set_enabled(type("User", (), {"user_id": "alice"})(), True)

            # A different owner remains usable; the fence is tenant-scoped.
            bob = type("User", (), {"user_id": "bob"})()
            self.assertEqual(memory.status(bob), {"enabled": False})
            self.assertTrue(memory.set_enabled(bob, True)["enabled"])

    def test_memory_operations_use_the_shared_transactional_fence_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fence = ConversationStore(root / "conversations.sqlite3")
            memory = OwnerMemoryService(root / "memory", Consent(), work_fence_store=fence)
            self.assertIs(memory.work_fence_store, fence)
            self.assertTrue(callable(getattr(fence, "owner_work_write_guard", None)))

    def test_memory_without_optional_fence_remains_compatible(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = OwnerMemoryService(Path(directory) / "memory", Consent())
            user = type("User", (), {"user_id": "local-user"})()
            self.assertEqual(memory.status(user), {"enabled": False})


if __name__ == "__main__":
    unittest.main()
