"""Owner-scoped memory lifecycle and erasure tests."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService


class OwnerMemoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.owner = SimpleNamespace(user_id="owner-one")
        self.other = SimpleNamespace(user_id="owner-two")
        self.service = OwnerMemoryService(
            root / "memory",
            MemoryConsentStore(root / "memory-consent.json"),
        )

    def test_erase_revokes_consent_before_removing_all_owner_entries(self):
        self.service.set_enabled(self.owner, True)
        first = self.service.remember(self.owner, "first private fact")
        second = self.service.remember(self.owner, "second private fact")
        self.service.set_enabled(self.other, True)
        other = self.service.remember(self.other, "other owner's fact")

        self.assertEqual(self.service.erase(self.owner), {"deleted": 2})
        self.assertEqual(self.service.status(self.owner), {"enabled": False})
        self.assertEqual(self.service.list(self.owner), [])
        self.assertEqual(self.service.list(self.other)[0]["id"], other["id"])
        self.assertNotEqual(first["id"], second["id"])
        with self.assertRaisesRegex(PermissionError, "memory_consent_required"):
            self.service.remember(self.owner, "must not be recreated")

    def test_empty_search_query_does_not_return_unrelated_saved_memory(self):
        self.service.set_enabled(self.owner, True)
        self.service.remember(self.owner, "tea is my preferred morning drink")
        adapter = self.service.context_for_owner(self.owner.user_id)
        self.assertEqual(adapter.context_entries(query="!!! I", limit=10), [])
        self.assertEqual(adapter.context_entries(query="tea morning", limit=10)[0]["text"],
                         "tea is my preferred morning drink")

    def test_repeated_erase_is_idempotent(self):
        self.service.set_enabled(self.owner, True)
        self.service.remember(self.owner, "erase once")
        self.assertEqual(self.service.erase(self.owner), {"deleted": 1})
        self.assertEqual(self.service.erase(self.owner), {"deleted": 0})
        self.assertEqual(self.service.status(self.owner), {"enabled": False})


if __name__ == "__main__":
    unittest.main()
