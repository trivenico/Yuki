import tempfile
import unittest
from pathlib import Path

from companion.memory import OwnerMemoryContextFactory


class OwnerMemoryContextFactoryTests(unittest.TestCase):
    def test_store_for_owner_is_stable_and_owner_isolated(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryContextFactory(directory, consent_for_owner=lambda _owner: False)
            first = factory.store_for_owner("owner-a")
            self.assertEqual(first.path, factory.store_for_owner("owner-a").path)
            self.assertNotEqual(first.path, factory.store_for_owner("owner-b").path)
            saved = first.add("A private note", category="note")
            self.assertEqual(factory.store_for_owner("owner-a").list(), [saved])
            self.assertEqual(factory.store_for_owner("owner-b").list(), [])

    def test_context_consent_is_independent_from_explicit_note_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            consent = {"owner-a": False}
            factory = OwnerMemoryContextFactory(directory, consent_for_owner=lambda owner: consent[owner])
            store = factory.store_for_owner("owner-a")
            store.add("Keep this note")
            adapter = factory("owner-a")
            self.assertEqual(adapter.context_entries(query="note"), [])
            consent["owner-a"] = True
            adapter = factory("owner-a")
            self.assertEqual(len(adapter.context_entries(query="note")), 1)

    def test_invalid_owner_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryContextFactory(directory, consent_for_owner=lambda _owner: False)
            for owner in ("", " ", "x" * 257, None):
                with self.subTest(owner=owner), self.assertRaises(ValueError):
                    factory.store_for_owner(owner)


if __name__ == "__main__":
    unittest.main()
