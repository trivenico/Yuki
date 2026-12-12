import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryContextAdapter, MemoryStore, OwnerMemoryContextFactory
from core.memory_context import build_memory_context_system_text


class OwnerMemoryContextTests(unittest.TestCase):
    def test_factory_isolates_each_authenticated_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryContextFactory(
                Path(directory), consent_for_owner=lambda owner_id: True,
            )
            alice = factory("alice")
            bob = factory("bob")
            alice.store.add("Alice prefers concise answers", category="preference")
            bob.store.add("Bob prefers detailed answers", category="preference")

            alice_context = build_memory_context_system_text(alice, "concise answers")
            bob_context = build_memory_context_system_text(bob, "detailed answers")

            self.assertIn("Alice prefers concise answers", alice_context)
            self.assertNotIn("Bob prefers detailed answers", alice_context)
            self.assertIn("Bob prefers detailed answers", bob_context)
            self.assertNotIn("Alice prefers concise answers", bob_context)
            self.assertNotEqual(alice.store.path, bob.store.path)

    def test_consent_disabled_is_a_noop_even_when_memory_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryContextFactory(
                Path(directory), consent_for_owner=lambda owner_id: False,
            )
            adapter = factory("owner")
            adapter.store.add("Private saved note")
            self.assertIsNone(build_memory_context_system_text(adapter, "saved note"))

    def test_factory_requires_explicit_boolean_consent_result(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryContextFactory(
                Path(directory), consent_for_owner=lambda owner_id: "yes",
            )
            with self.assertRaisesRegex(TypeError, "boolean"):
                factory("owner")

    def test_factory_rejects_invalid_owner_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryContextFactory(
                Path(directory), consent_for_owner=lambda owner_id: True,
            )
            for owner_id in ("", "  ", None, "x" * 257):
                with self.subTest(owner_id=owner_id):
                    with self.assertRaises(ValueError):
                        factory(owner_id)

    def test_memory_store_marks_explicitly_saved_notes_and_ranks_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            first = store.add("I prefer tea in the morning", category="preference")
            store.add("Deployment uses a staging environment")
            entries = store.context_entries(query="tea morning", limit=10)
            self.assertEqual(entries[0]["id"], first["id"])
            self.assertEqual(entries[0]["provenance"], "owner_explicit")

    def test_adapter_rejects_ambiguous_consent_state(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "boolean"):
                MemoryContextAdapter(MemoryStore(Path(directory) / "memory.json"), enabled=1)


if __name__ == "__main__":
    unittest.main()
