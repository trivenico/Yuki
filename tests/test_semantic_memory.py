import math
import pytest

from core.semantic_memory import SemanticMemoryError, cosine_similarity, rank_semantic_memories


class FakeLocalEmbedder:
    local_only = True
    network_access = False

    def __init__(self, vectors):
        self.vectors = vectors

    def embed(self, text):
        return self.vectors[text]


def test_cosine_similarity_and_dimension_validation():
    assert cosine_similarity([1.0, 0.0], [0.5, 0.5]) == pytest.approx(0.70710678)
    with pytest.raises(SemanticMemoryError):
        cosine_similarity([1.0], [1.0, 0.0])


def test_hybrid_ranking_preserves_provenance_and_lexical_signal():
    memories = [
        {"id": "a", "text": "A relevant memory", "provenance": "owner_explicit"},
        {"id": "b", "text": "Another related memory", "provenance": "owner_confirmed"},
        {"id": "c", "text": "Unrelated memory", "provenance": "owner_explicit"},
    ]
    embedder = FakeLocalEmbedder({
        "query": [1.0, 0.0], "A relevant memory": [0.8, 0.2],
        "Another related memory": [1.0, 0.0], "Unrelated memory": [-1.0, 0.0],
    })
    ranked = rank_semantic_memories(
        "query", memories, embedder=embedder,
        lexical_scores={"a": 10.0, "b": 1.0}, min_similarity=0.2,
    )
    assert [item["id"] for item in ranked] == ["a", "b"]
    assert ranked[0]["provenance"] == "owner_explicit"


def test_rejects_network_provider_and_duplicate_ids():
    class RemoteProvider(FakeLocalEmbedder):
        network_access = True
    with pytest.raises(SemanticMemoryError, match="network"):
        rank_semantic_memories("q", [], embedder=RemoteProvider({"q": [1.0]}))
    provider = FakeLocalEmbedder({"q": [1.0], "m": [1.0]})
    duplicate = [{"id": "m", "text": "m"}, {"id": "m", "text": "m"}]
    with pytest.raises(SemanticMemoryError, match="duplicate"):
        rank_semantic_memories("q", duplicate, embedder=provider)


@pytest.mark.parametrize("vector", [[float("nan")], [float("inf")], [0.0]])
def test_rejects_invalid_vectors(vector):
    provider = FakeLocalEmbedder({"q": [1.0], "m": vector})
    with pytest.raises(SemanticMemoryError):
        rank_semantic_memories("q", [{"id": "m", "text": "m"}], embedder=provider)


def test_rejects_malformed_lexical_scores_and_dimension_mismatch():
    provider = FakeLocalEmbedder({"q": [1.0], "m": [1.0, 0.0]})
    with pytest.raises(SemanticMemoryError, match="dimension"):
        rank_semantic_memories("q", [{"id": "m", "text": "m"}], embedder=provider)
    provider = FakeLocalEmbedder({"q": [1.0], "m": [1.0]})
    with pytest.raises(SemanticMemoryError):
        rank_semantic_memories(
            "q", [{"id": "m", "text": "m"}], embedder=provider,
            lexical_scores={"m": math.nan},
        )


def test_deterministic_tie_breaking():
    provider = FakeLocalEmbedder({"q": [1.0], "z": [1.0], "a": [1.0]})
    ranked = rank_semantic_memories(
        "q", [{"id": "z", "text": "z"}, {"id": "a", "text": "a"}], embedder=provider,
    )
    assert [item["id"] for item in ranked] == ["a", "z"]
