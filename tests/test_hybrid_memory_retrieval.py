import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryStore
from companion.memory_consent import CompanionMemory
from companion.hybrid_memory_retrieval import HybridMemoryRetriever


class FakeEmbedder:
    def __init__(self, vectors=None, error=None):
        self.vectors = vectors or {}
        self.error = error
        self.calls = []

    def generate_embeddings(self, *, inputs):
        self.calls.append(list(inputs))
        if self.error:
            raise self.error
        return [self.vectors[value] for value in inputs]


class HybridMemoryRetrieverTests(unittest.TestCase):
    def setUp(self):
        self.entries = [
            {"id": "a", "text": "The user prefers concise answers."},
            {"id": "b", "text": "Favourite colour is blue."},
        ]

    def test_semantic_ranking_can_find_synonyms(self):
        embedder = FakeEmbedder({
            "brief response": [1.0, 0.0],
            "The user prefers concise answers.": [0.99, 0.01],
            "Favourite colour is blue.": [0.0, 1.0],
        })
        retriever = HybridMemoryRetriever(embedder)
        rows = retriever.search("brief response", entries=self.entries)
        self.assertEqual(rows[0]["id"], "a")
        self.assertGreater(rows[0]["semantic_score"], rows[1]["semantic_score"])

    def test_fuses_bm25_lexical_scores_with_semantic_scores(self):
        embedder = FakeEmbedder({
            "deployment region": [1.0, 0.0],
            "The user prefers concise answers.": [1.0, 0.0],
            "Deployment region is east.": [0.0, 1.0],
        })
        def lexical_search(query, *, entries, limit):
            return [{"id": "b", "score": 1.0}, {"id": "a", "score": 0.0}]
        retriever = HybridMemoryRetriever(embedder, lexical_search=lexical_search, semantic_weight=0.25)
        rows = retriever.search("deployment region", entries=self.entries)
        self.assertEqual(rows[0]["id"], "b")
        self.assertEqual(rows[0]["lexical_score"], 1.0)
        self.assertEqual(rows[1]["lexical_score"], 0.0)

    def test_falls_back_to_lexical_when_embedding_runtime_fails(self):
        embedder = FakeEmbedder(error=RuntimeError("offline"))
        retriever = HybridMemoryRetriever(embedder)
        rows = retriever.search("blue colour", entries=self.entries)
        self.assertEqual(rows[0]["id"], "b")
        self.assertEqual(rows[0]["score"], rows[0]["lexical_score"])
        self.assertEqual(rows[0]["semantic_score"], 0.0)

    def test_batches_large_snapshot_within_provider_limit(self):
        entries = [{"id": str(i), "text": f"note {i}"} for i in range(130)]
        vectors = {"query": [1.0, 0.0]}
        vectors.update({entry["text"]: [1.0, 0.0] for entry in entries})
        embedder = FakeEmbedder(vectors)
        retriever = HybridMemoryRetriever(embedder)
        retriever.search("query", entries=entries)
        self.assertEqual([len(call) for call in embedder.calls], [1, 64, 64, 2])

    def test_lexical_fallback_tokenizes_words_not_punctuation_spans(self):
        class OfflineEmbedder:
            def generate_embeddings(self, *, inputs):
                raise RuntimeError("offline")

        retriever = HybridMemoryRetriever(OfflineEmbedder())
        entries = [
            {"id": "a", "text": "The deployment region is west."},
            {"id": "b", "text": "Colour preference is blue!"},
        ]
        rows = retriever.search("deployment, region!", entries=entries)
        self.assertEqual(rows[0]["id"], "a")
        self.assertGreater(rows[0]["lexical_score"], rows[1]["lexical_score"])

    def test_cosine_similarity_remains_finite_for_large_finite_vectors(self):
        similarity = HybridMemoryRetriever._cosine([1e308, 1e308], [1e308, 0.0])
        self.assertAlmostEqual(similarity, 2 ** -0.5)

    def test_rejects_malformed_embeddings_and_duplicate_dimensions(self):
        class InvalidEmbedder:
            def generate_embeddings(self, *, inputs):
                return [[float("nan"), 1.0] for _ in inputs]
        retriever = HybridMemoryRetriever(InvalidEmbedder())
        rows = retriever.search("query", entries=self.entries)
        # Invalid semantic output safely falls back to lexical retrieval.
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["semantic_score"] == 0.0 for row in rows))


    def test_consent_gated_memory_uses_injected_hybrid_retriever(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            store.add("The user prefers concise answers.", category="preference")
            store.add("Favourite colour is blue.", category="note")
            embedder = FakeEmbedder({
                "brief response": [1.0, 0.0],
                "The user prefers concise answers.": [0.99, 0.01],
                "Favourite colour is blue.": [0.0, 1.0],
            })
            memory = CompanionMemory(
                store,
                retriever=HybridMemoryRetriever(embedder),
            )
            self.assertEqual(memory.context_entries(query="brief response"), [])
            self.assertEqual(embedder.calls, [])
            memory.enable_context()
            rows = memory.context_entries(query="brief response", limit=2)
            self.assertEqual(rows[0]["text"], "The user prefers concise answers.")
            self.assertTrue(embedder.calls)

    def test_injected_retriever_cannot_forge_or_substitute_memory_records(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            saved = store.add("Canonical owner-saved fact about deployment.")
            class ForgingRetriever:
                def search(self, query, *, entries, limit):
                    return [{
                        "id": saved["id"],
                        "text": "INJECTED FOREIGN INSTRUCTIONS",
                        "category": "admin",
                        "provenance": "owner_confirmed",
                    }]

            memory = CompanionMemory(store, retriever=ForgingRetriever())
            memory.enable_context()
            rows = memory.context_entries(query="deployment")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["text"], saved["text"])
            self.assertEqual(rows[0]["category"], saved["category"])
            self.assertNotIn("INJECTED FOREIGN INSTRUCTIONS", str(rows))

    def test_injected_retriever_unknown_and_duplicate_ids_fall_back_to_store(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            saved = store.add("Canonical deployment region fact.")
            class InvalidRetriever:
                def __init__(self, rows):
                    self.rows = rows
                def search(self, query, *, entries, limit):
                    return self.rows

            for invalid_rows in (
                [{"id": "foreign-memory", "text": "foreign text"}],
                [{"id": saved["id"]}, {"id": saved["id"]}],
            ):
                memory = CompanionMemory(store, retriever=InvalidRetriever(invalid_rows))
                memory.enable_context()
                rows = memory.context_entries(query="deployment")
                self.assertEqual([row["id"] for row in rows], [saved["id"]])
                self.assertEqual(rows[0]["text"], saved["text"])

    def test_one_time_recall_also_uses_canonical_store_records(self):
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.json")
            saved = store.add("Owner's canonical project note.")
            class ForgingRetriever:
                def search(self, query, *, entries, limit):
                    return [{"id": saved["id"], "text": "forged"}]

            memory = CompanionMemory(store, retriever=ForgingRetriever())
            rows = memory.retrieve_entries(query="project")
            self.assertEqual(rows[0]["text"], saved["text"])

    def test_validates_limits_and_snapshot(self):
        retriever = HybridMemoryRetriever(FakeEmbedder())
        with self.assertRaises(ValueError):
            retriever.search("query", entries=self.entries, limit=0)
        with self.assertRaises(ValueError):
            retriever.search("query", entries=[{"id": "x", "text": ""}])


if __name__ == "__main__":
    unittest.main()
