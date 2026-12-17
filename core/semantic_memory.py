"""Optional local-only semantic reranking for owner-approved memory.

This module has no model dependency and performs no I/O. Callers inject a
trusted embedding provider; cloud/network-backed providers are rejected.
Lexical retrieval remains the safe fallback when no provider is configured.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Protocol, Any


class SemanticMemoryError(ValueError):
    """Raised when semantic retrieval inputs or provider output are unsafe."""


class LocalEmbeddingProvider(Protocol):
    """Trusted in-process embedding provider contract."""

    local_only: bool
    network_access: bool

    def embed(self, text: str) -> Sequence[float]:
        """Return one finite, fixed-dimension embedding."""


def _validated_vector(value: Any, *, dimension: int | None = None) -> tuple[float, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise SemanticMemoryError("Embedding must be a numeric sequence.")
    if not 1 <= len(value) <= 8192:
        raise SemanticMemoryError("Embedding dimension is outside supported bounds.")
    vector: list[float] = []
    for component in value:
        if isinstance(component, bool) or not isinstance(component, (int, float)):
            raise SemanticMemoryError("Embedding contains a non-numeric component.")
        number = float(component)
        if not math.isfinite(number):
            raise SemanticMemoryError("Embedding contains a non-finite component.")
        vector.append(number)
    if dimension is not None and len(vector) != dimension:
        raise SemanticMemoryError("Embedding dimensions do not match.")
    norm = math.sqrt(sum(component * component for component in vector))
    if norm <= 1e-12:
        raise SemanticMemoryError("Embedding must have a non-zero norm.")
    return tuple(component / norm for component in vector)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Compute cosine similarity after strict, finite vector validation."""
    a = _validated_vector(left)
    b = _validated_vector(right, dimension=len(a))
    return max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))


def rank_semantic_memories(
    query: str,
    memories: Sequence[Mapping[str, Any]],
    *,
    embedder: LocalEmbeddingProvider,
    lexical_scores: Mapping[str, float] | None = None,
    limit: int = 10,
    min_similarity: float = 0.20,
) -> list[dict[str, Any]]:
    """Rerank bounded memory candidates using local embeddings plus lexical rank.

    The returned entries are copies of the original mappings, preserving their
    provenance and correction metadata. This function never persists vectors.
    """
    if not isinstance(query, str) or not query.strip() or len(query) > 20_000:
        raise SemanticMemoryError("Query must be non-empty text up to 20000 characters.")
    if not isinstance(memories, Sequence) or isinstance(memories, (str, bytes)) or len(memories) > 2000:
        raise SemanticMemoryError("Memory candidates must be a bounded sequence.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        raise SemanticMemoryError("Limit must be between 1 and 10.")
    if (isinstance(min_similarity, bool) or not isinstance(min_similarity, (int, float))
            or not math.isfinite(min_similarity) or not -1.0 <= min_similarity <= 1.0):
        raise SemanticMemoryError("Minimum similarity must be finite and between -1 and 1.")
    if getattr(embedder, "local_only", False) is not True or getattr(embedder, "network_access", True) is not False:
        raise SemanticMemoryError("Only explicitly local, network-disabled embedding providers are allowed.")
    method = getattr(embedder, "embed", None)
    if not callable(method):
        raise SemanticMemoryError("Embedding provider must implement embed().")

    query_vector = _validated_vector(method(query))
    candidates: list[tuple[float, str, dict[str, Any], float]] = []
    for memory in memories:
        if not isinstance(memory, Mapping):
            raise SemanticMemoryError("Memory candidate must be a mapping.")
        memory_id, content = memory.get("id"), memory.get("text")
        if not isinstance(memory_id, str) or not memory_id or len(memory_id) > 128:
            raise SemanticMemoryError("Memory candidate has an invalid id.")
        if not isinstance(content, str) or not content.strip() or len(content) > 4000:
            raise SemanticMemoryError("Memory candidate has invalid text.")
        vector = _validated_vector(method(content), dimension=len(query_vector))
        similarity = sum(a * b for a, b in zip(query_vector, vector))
        if similarity < min_similarity:
            continue
        lexical = 0.0
        if lexical_scores is not None and memory_id in lexical_scores:
            raw = lexical_scores[memory_id]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw < 0:
                raise SemanticMemoryError("Lexical score must be finite and non-negative.")
            lexical = raw
        candidates.append((similarity, memory_id, dict(memory), lexical))

    max_lexical = max((row[3] for row in candidates), default=0.0)
    ranked = []
    for similarity, memory_id, item, lexical in candidates:
        lexical_component = lexical / max_lexical if max_lexical > 0 else 0.0
        combined = 0.70 * max(0.0, similarity) + 0.30 * lexical_component
        ranked.append((combined, similarity, memory_id, item))
    ranked.sort(key=lambda row: (-row[0], -row[1], row[2]))
    return [item for _, _, _, item in ranked[:limit]]
