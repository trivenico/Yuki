"""Opt-in hybrid retrieval over an owner-scoped memory snapshot.

Embeddings are computed on demand through an injected provider. This module
never persists vectors or chooses a network/provider endpoint itself. Callers
must enforce memory-context consent before invoking it.
"""
from __future__ import annotations

import math
import re
from typing import Any, Callable, Iterable, Mapping


MAX_DOCUMENTS = 200
MAX_TEXT_CHARS = 8_000
MAX_EMBEDDING_BATCH = 64


class HybridMemoryRetriever:
    """Combine semantic similarity with lexical overlap; fall back safely."""

    def __init__(
        self,
        embedding_provider: Any,
        *,
        lexical_search: Callable[..., Iterable[Mapping[str, Any]]] | None = None,
        semantic_weight: float = 0.65,
    ) -> None:
        embed = getattr(embedding_provider, "generate_embeddings", None)
        if not callable(embed):
            raise TypeError("embedding_provider must expose generate_embeddings().")
        if lexical_search is not None and not callable(lexical_search):
            raise TypeError("lexical_search must be callable.")
        if (
            isinstance(semantic_weight, bool)
            or not isinstance(semantic_weight, (int, float))
            or not math.isfinite(semantic_weight)
            or not 0.0 <= semantic_weight <= 1.0
        ):
            raise ValueError("semantic_weight must be between 0 and 1.")
        self._embed = embed
        self._lexical_search = lexical_search
        self.semantic_weight = float(semantic_weight)

    @staticmethod
    def _tokens(value: str) -> set[str]:
        return set(re.findall(r"[^\W_]{2,}", value.casefold(), flags=re.UNICODE))

    @staticmethod
    def _cosine(left: list[float], right: list[float]) -> float:
        if len(left) != len(right) or not left:
            raise ValueError("embedding dimensions do not match.")
        left_scale = max(abs(value) for value in left)
        right_scale = max(abs(value) for value in right)
        if left_scale == 0.0 or right_scale == 0.0:
            return 0.0
        left_unit = [value / left_scale for value in left]
        right_unit = [value / right_scale for value in right]
        dot = math.fsum(a * b for a, b in zip(left_unit, right_unit))
        left_norm = math.sqrt(math.fsum(value * value for value in left_unit))
        right_norm = math.sqrt(math.fsum(value * value for value in right_unit))
        if left_norm == 0.0 or right_norm == 0.0:
            return 0.0
        similarity = dot / (left_norm * right_norm)
        if not math.isfinite(similarity):
            raise ValueError("embedding similarity is non-finite.")
        return max(-1.0, min(1.0, similarity))

    @staticmethod
    def _validate_vectors(vectors: Any, expected: int) -> list[list[float]]:
        if not isinstance(vectors, list) or len(vectors) != expected:
            raise ValueError("embedding provider returned an invalid vector count.")
        normalized: list[list[float]] = []
        dimensions: int | None = None
        for vector in vectors:
            if not isinstance(vector, list) or not 1 <= len(vector) <= 16_384:
                raise ValueError("embedding provider returned an invalid vector.")
            if dimensions is None:
                dimensions = len(vector)
            if len(vector) != dimensions:
                raise ValueError("embedding dimensions are inconsistent.")
            if any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                for value in vector
            ):
                raise ValueError("embedding provider returned non-finite values.")
            normalized.append([float(value) for value in vector])
        return normalized

    def _semantic_scores(self, query: str, documents: list[str]) -> list[float]:
        query_vector = self._validate_vectors(self._embed(inputs=[query]), 1)[0]
        scores: list[float] = []
        for offset in range(0, len(documents), MAX_EMBEDDING_BATCH):
            batch = documents[offset:offset + MAX_EMBEDDING_BATCH]
            vectors = self._validate_vectors(self._embed(inputs=batch), len(batch))
            scores.extend(
                max(0.0, self._cosine(query_vector, vector))
                for vector in vectors
            )
        return scores

    def search(
        self,
        query: str,
        *,
        entries: Iterable[Mapping[str, Any]],
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        if not isinstance(query, str) or not query.strip() or len(query) > 4_000:
            raise ValueError("query must be non-empty bounded text.")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("limit must be between 1 and 20.")
        if isinstance(entries, (str, bytes, dict)):
            raise ValueError("entries must be a collection of memory records.")
        snapshot = list(entries)
        if len(snapshot) > MAX_DOCUMENTS:
            raise ValueError("memory snapshot exceeds the retrieval limit.")
        for entry in snapshot:
            if (
                not isinstance(entry, Mapping)
                or not isinstance(entry.get("id"), str)
                or not isinstance(entry.get("text"), str)
                or not entry["text"].strip()
                or len(entry["text"]) > MAX_TEXT_CHARS
            ):
                raise ValueError("memory snapshot contains an invalid entry.")
        if not snapshot:
            return []

        lexical_scores: dict[str, float] = {}
        if self._lexical_search is not None:
            lexical_rows = self._lexical_search(query, entries=snapshot, limit=MAX_DOCUMENTS)
            if not isinstance(lexical_rows, (list, tuple)):
                raise ValueError("lexical retriever must return a list or tuple.")
            for row in lexical_rows:
                if isinstance(row, Mapping) and isinstance(row.get("id"), str):
                    score = row.get("score", 0.0)
                    if (
                        isinstance(score, (int, float))
                        and not isinstance(score, bool)
                        and math.isfinite(score)
                    ):
                        lexical_scores[row["id"]] = max(0.0, min(1.0, float(score)))

        try:
            semantic_scores = self._semantic_scores(
                query, [entry["text"] for entry in snapshot]
            )
        except Exception:
            # Semantic search is an optional enhancement; preserve the known
            # lexical behaviour if the local embedding runtime is unavailable.
            semantic_scores = [0.0] * len(snapshot)
            semantic_available = False
        else:
            semantic_available = True

        query_tokens = self._tokens(query)
        ranked: list[tuple[float, str, dict[str, Any]]] = []
        for position, (entry, semantic) in enumerate(zip(snapshot, semantic_scores)):
            lexical = lexical_scores.get(entry["id"])
            if lexical is None:
                document_tokens = self._tokens(entry["text"])
                union = query_tokens | document_tokens
                lexical = len(query_tokens & document_tokens) / len(union) if union else 0.0
            if semantic_available:
                score = (
                    self.semantic_weight * semantic
                    + (1.0 - self.semantic_weight) * lexical
                )
            else:
                score = lexical
            ranked.append((score, position, dict(entry, semantic_score=semantic,
                                                    lexical_score=lexical)))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        return [
            dict(row, score=round(score, 6))
            for score, _, row in ranked[:limit]
        ]


__all__ = ["HybridMemoryRetriever"]
