import math
import unittest

from core.semantic_memory import (
    SemanticMemoryError,
    cosine_similarity,
    rank_semantic_memories,
)


class FakeLocalEmbedder:
    local_only = True
    network_access = False

    def __init__(self, vectors):
        self.vectors = vectors

    def embed(self, text):
        return self.vectors[text]


class SemanticMemoryTests(unittest.TestCase):
    def test_cosine_similarity_validates_and_compares_vectors(self):
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [0.5, 0.5]), 0.70710678)
        with self.assertRaises(SemanticMemoryError):
            cosine_similarity([1.0], [1.0, 0.0])

    def test_hybrid_ranking_preserves_provenance_and_uses_lexical_signal(self):
        memories = [
            {"id": "a", "text": "A relevant memory", "provenance": "owner_explicit"},
            {"id": "b", "text": "Another related memory", "provenance": "owner_confirmed"},
            {"id": "c", "text": "Unrelated memory", "provenance": "owner_explicit"},
        ]
        embedder = FakeLocalEmbedder({
            "query": [1.0, 0.0],
            "A relevant memory": [0.8, 0.2],
            "Another related memory": [1.0, 0.0],
            "Unrelated memory": [-1.0, 0.0],
        })
        ranked = rank_semantic_memories(
            "query", memories, embedder=embedder,
            lexical_scores={"a": 10.0, "b": 1.0}, min_similarity=0.2,
        )
        self.assertEqual([item["id"] for item in ranked], ["a", "b"])
        self.assertEqual(ranked[0]["provenance"], "owner_explicit")
        self.assertEqual(ranked[1]["provenance"], "owner_confirmed")

    def test_rejects_provider_that_can_use_network(self):
        class RemoteProvider(FakeLocalEmbedder):
            network_access = True
        with self.assertRaisesRegex(SemanticMemoryError, "local"):
            rank_semantic_memories("q", [], embedder=RemoteProvider({"q": [1.0]}))

    def test_rejects_non_finite_zero_and_dimension_mismatch_vectors(self):
        memories = [{"id": "m", "text": "memory"}]
        for vector in ([float("nan")], [float("inf")], [0.0]):
            provider = FakeLocalEmbedder({"q": [1.0], "memory": vector})
            with self.subTest(vector=vector), self.assertRaises(SemanticMemoryError):
                rank_semantic_memories("q", memories, embedder=provider)
        provider = FakeLocalEmbedder({"q": [1.0], "memory": [1.0, 0.0]})
        with self.assertRaisesRegex(SemanticMemoryError, "dimensions"):
            rank_semantic_memories("q", memories, embedder=provider)

    def test_rejects_malformed_lexical_scores(self):
        provider = FakeLocalEmbedder({"q": [1.0], "memory": [1.0]})
        with self.assertRaises(SemanticMemoryError):
            rank_semantic_memories(
                "q", [{"id": "m", "text": "memory"}],
                embedder=provider, lexical_scores={"m": math.nan},
            )

    def test_deterministic_tie_breaking_by_memory_id(self):
        provider = FakeLocalEmbedder({
            "q": [1.0, 0.0], "z memory": [1.0, 0.0], "a memory": [1.0, 0.0],
        })
        ranked = rank_semantic_memories(
            "q", [{"id": "z", "text": "z memory"}, {"id": "a", "text": "a memory"}],
            embedder=provider,
        )
        self.assertEqual([item["id"] for item in ranked], ["a", "z"])


if ( __name__ == "__main__"):
    unittest.main()
