import tempfile
import unittest
from pathlib import Path

from companion.memory import (
    MemoryConsentStore, MemoryContextAdapter, MemoryStore, OwnerMemoryContextFactory,
)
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

    def test_context_query_without_searchable_terms_returns_no_notes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            store.add("A note that should not be injected for punctuation")
            self.assertEqual(store.context_entries(query="!!! I", limit=10), [])

    def test_memory_store_marks_explicitly_saved_notes_and_ranks_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            first = store.add("I prefer tea in the morning", category="preference")
            store.add("Deployment uses a staging environment")
            entries = store.context_entries(query="tea morning", limit=10)
            self.assertEqual(entries[0]["id"], first["id"])
            self.assertEqual(entries[0]["provenance"], "owner_explicit")

    def test_consent_is_persisted_per_owner_and_defaults_to_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "consent.json"
            first_instance = MemoryConsentStore(path)
            self.assertFalse(first_instance.is_enabled("alice"))
            first_instance.set_enabled("alice", True)
            first_instance.set_enabled("bob", False)

            restarted_instance = MemoryConsentStore(path)
            self.assertTrue(restarted_instance.is_enabled("alice"))
            self.assertFalse(restarted_instance.is_enabled("bob"))
            restarted_instance.set_enabled("alice", False)
            self.assertFalse(first_instance.is_enabled("alice"))

    def test_consent_store_rejects_non_boolean_decisions(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryConsentStore(Path(directory) / "consent.json")
            with self.assertRaisesRegex(TypeError, "boolean"):
                store.set_enabled("owner", 1)

    def test_consent_store_corruption_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "consent.json"
            path.write_text('{"owner": "enabled"}', encoding="utf-8")
            store = MemoryConsentStore(path)
            with self.assertRaisesRegex(RuntimeError, "invalid structure"):
                store.is_enabled("owner")

    def test_consent_store_drives_owner_memory_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            consent = MemoryConsentStore(root / "consent.json")
            factory = OwnerMemoryContextFactory(
                root / "owners", consent_for_owner=consent.is_enabled,
            )
            self.assertFalse(factory("owner").context_enabled)
            consent.set_enabled("owner", True)
            self.assertTrue(factory("owner").context_enabled)
            consent.set_enabled("owner", False)
            self.assertFalse(factory("owner").context_enabled)

    def test_adapter_rejects_ambiguous_consent_state(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "boolean"):
                MemoryContextAdapter(MemoryStore(Path(directory) / "memory.json"), enabled=1)

    def test_memory_retrieval_supports_japanese_cjk_text(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            saved = store.add("私は東京が好きです", category="preference")
            entries = store.context_entries(query="東京が好き", limit=10)
            self.assertEqual(entries[0]["id"], saved["id"])

    def test_memory_retrieval_normalizes_unicode_compatibility_and_accents(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            full_width = store.add("Ｙｕｋｉ uses Python tools")
            composed = store.add("I enjoy café music")
            self.assertEqual(
                store.context_entries(query="Yuki Python", limit=10)[0]["id"],
                full_width["id"],
            )
            self.assertEqual(
                store.context_entries(query="cafe\u0301 music", limit=10)[0]["id"],
                composed["id"],
            )

    def test_memory_retrieval_supports_cyrillic_text(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            saved = store.add("Я предпочитаю краткие ответы", category="preference")
            entries = store.context_entries(query="краткие ответы", limit=10)
            self.assertEqual(entries[0]["id"], saved["id"])

    def test_memory_retrieval_prefers_exact_phrase_over_broad_keyword_overlap(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            broad = store.add(
                "Deploy notes mention staging, release checks, logs, dashboards, and alerts."
            )
            exact = store.add("Deploy staging before production", category="preference")
            entries = store.context_entries(query="deploy staging", limit=10)
            self.assertEqual(entries[0]["id"], exact["id"])
            self.assertIn(broad["id"], [entry["id"] for entry in entries])

    def test_memory_retrieval_uses_repeated_term_frequency(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            weak = store.add("Python deployment notes")
            strong = store.add("Python Python Python deployment")
            entries = store.context_entries(query="Python deployment", limit=10)
            self.assertEqual(entries[0]["id"], strong["id"])
            self.assertIn(weak["id"], [entry["id"] for entry in entries])

    def test_memory_retrieval_returns_no_unrelated_keyword_match(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            store.add("I prefer quiet mornings", category="preference")
            store.add("The deployment uses a staging environment")
            entries = store.context_entries(query="quantum entanglement", limit=10)
            self.assertEqual(entries, [])

    def test_semantic_reranking_is_opt_in_and_cannot_add_candidates(self):
        class Embedder:
            local_only = True
            network_access = False
            def embed(self, text):
                return {
                    "Python": [1.0, 0.0],
                    "Python notes": [0.8, 0.2],
                    "Python staging notes": [1.0, 0.0],
                }[text]

        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            first = store.add("Python notes")
            second = store.add("Python staging notes")
            store.add("Unrelated astronomy note")
            adapter = MemoryContextAdapter(store, enabled=True, semantic_embedder=Embedder())
            ranked = adapter.context_entries(query="Python", limit=2)
            self.assertEqual({item["id"] for item in ranked}, {first["id"], second["id"]})

    def test_semantic_provider_failure_falls_back_to_lexical_results(self):
        class BrokenEmbedder:
            local_only = True
            network_access = False
            def embed(self, text):
                raise RuntimeError("local model unavailable")

        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            saved = store.add("Python deployment notes")
            adapter = MemoryContextAdapter(store, enabled=True, semantic_embedder=BrokenEmbedder())
            self.assertEqual(adapter.context_entries(query="Python deployment", limit=5)[0]["id"], saved["id"])

    def test_factory_does_not_resolve_semantic_provider_without_consent(self):
        calls = []
        class Embedder:
            local_only = True
            network_access = False
            def embed(self, text):
                return [1.0]
        with tempfile.TemporaryDirectory() as directory:
            factory = OwnerMemoryContextFactory(
                Path(directory), consent_for_owner=lambda _: False,
                semantic_embedder_for_owner=lambda owner: calls.append(owner) or Embedder(),
            )
            adapter = factory("owner")
            self.assertIsNone(adapter.semantic_embedder)
            self.assertEqual(calls, [])

    def test_update_preserves_creation_time_and_records_correction(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            original = store.add("I prefer tea", category="preference")
            corrected = store.update(original["id"], "I prefer green tea", confidence=0.9)
            self.assertEqual(corrected["created_at"], original["created_at"])
            self.assertEqual(corrected["text"], "I prefer green tea")
            self.assertEqual(corrected["provenance"], "owner_corrected")
            self.assertEqual(corrected["confidence"], 0.9)
            self.assertEqual(corrected["correction_history"][0]["previous_text"], "I prefer tea")
            self.assertIn("updated_at", corrected)

    def test_update_rejects_invalid_confidence_without_mutating_memory(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            original = store.add("Keep this note")
            for invalid in (True, float("nan"), float("inf"), -0.1, 1.1):
                with self.subTest(confidence=invalid), self.assertRaises(ValueError):
                    store.update(original["id"], "Changed", confidence=invalid)
            self.assertEqual(store.list(1)[0]["text"], "Keep this note")

    def test_update_missing_memory_returns_none(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            self.assertIsNone(store.update("missing", "replacement"))


if __name__ == "__main__":
    unittest.main()
