"""Optional local-only semantic reranking for owner-approved memory.

No model or network dependency is imported here. Callers inject a trusted
in-process embedding provider; lexical retrieval remains the fallback.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Protocol


class SemanticMemoryError(ValueError):
    """Unsafe semantic retrieval input or provider output."""


class LocalEmbeddingProvider(Protocol):
    local_only: bool
    network_access: bool

    def embed(self, text: str) -> Sequence[float]: ...


def _validated_vector(value: Any, *, dimension: int | None = None) -> tuple[float, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise SemanticMemoryError("embedding_must_be_numeric_sequence")
    if not 1 <= len(value) <= 8192:
        raise SemanticMemoryError("embedding_dimension_out_of_bounds")
    vector: list[float] = []
    for component in value:
        if isinstance(component, bool) or not isinstance(component, (int, float)):
            raise SemanticMemoryError("embedding_component_not_numeric")
        number = float(component)
        if not math.isfinite(number):
            raise SemanticMemoryError("embedding_component_not_finite")
        vector.append(number)
    if dimension is not None and len(vector) != dimension:
        raise SemanticMemoryError("embedding_dimension_mismatch")
    norm = math.sqrt(sum(component * component for component in vector))
    if norm <= 1e-12:
        raise SemanticMemoryError("embedding_zero_norm")
    return tuple(component / norm for component in vector)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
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
    """Rerank bounded candidates; preserve provenance and never persist vectors."""
    if not isinstance(query, str) or not query.strip() or len(query) > 20_000:
        raise SemanticMemoryError("query_invalid")
    if isinstance(memories, (str, bytes)) or not isinstance(memories, Sequence) or len(memories) > 2000:
        raise SemanticMemoryError("memory_candidates_unbounded_or_invalid")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        raise SemanticMemoryError("limit_out_of_bounds")
    if (isinstance(min_similarity, bool) or not isinstance(min_similarity, (int, float))
            or not math.isfinite(min_similarity) or not -1.0 <= min_similarity <= 1.0):
        raise SemanticMemoryError("minimum_similarity_invalid")
    if getattr(embedder, "local_only", False) is not True or getattr(embedder, "network_access", True) is not False:
        raise SemanticMemoryError("network_capable_embedding_provider_forbidden")
    method = getattr(embedder, "embed", None)
    if not callable(method):
        raise SemanticMemoryError("embedding_provider_missing_embed")

    query_vector = _validated_vector(method(query))
    candidates: list[tuple[float, str, dict[str, Any], float]] = []
    seen_ids: set[str] = set()
    for memory in memories:
        if not isinstance(memory, Mapping):
            raise SemanticMemoryError("memory_candidate_invalid")
        memory_id, content = memory.get("id"), memory.get("text")
        if not isinstance(memory_id, str) or not memory_id or len(memory_id) > 128:
            raise SemanticMemoryError("memory_id_invalid")
        if memory_id in seen_ids:
            raise SemanticMemoryError("duplicate_memory_id")
        seen_ids.add(memory_id)
        if not isinstance(content, str) or not content.strip() or len(content) > 4000:
            raise SemanticMemoryError("memory_text_invalid")
        vector = _validated_vector(method(content), dimension=len(query_vector))
        similarity = sum(a * b for a, b in zip(query_vector, vector))
        if similarity < min_similarity:
            continue
        lexical = 0.0
        if lexical_scores is not None and memory_id in lexical_scores:
            raw = lexical_scores[memory_id]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw < 0:
                raise SemanticMemoryError("lexical_score_invalid")
            lexical = float(raw)
        candidates.append((similarity, memory_id, dict(memory), lexical))

    max_lexical = max((row[3] for row in candidates), default=0.0)
    ranked = []
    for similarity, memory_id, item, lexical in candidates:
        lexical_component = lexical / max_lexical if max_lexical > 0 else 0.0
        combined = 0.70 * max(0.0, similarity) + 0.30 * lexical_component
        ranked.append((combined, similarity, memory_id, item))
    ranked.sort(key=lambda row: (-row[0], -row[1], row[2]))
    return [item for _, _, _, item in ranked[:limit]]
