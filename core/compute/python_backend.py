"""Dependency-free CPU reference for bounded vector similarity."""
from __future__ import annotations

import math
from numbers import Real
from typing import Sequence

from core.compute.backend import SimilarityResult

_MAX_DIMENSIONS = 65_536
_MAX_CANDIDATES = 100_000
_MAX_TOTAL_VECTOR_VALUES = 500_000
_MAX_TOP_K = 10_000


class PythonSimilarityBackend:
    """Deterministic cosine similarity baseline using only the Python stdlib.

    This ranks numeric vectors only. It does not load documents, enforce
    workspace permissions, or decide whether a candidate may be disclosed.
    Callers must authorize/filter candidates before passing them here.
    """

    def top_k_cosine(
        self,
        query: Sequence[float],
        candidates: Sequence[Sequence[float]],
        *,
        k: int,
    ) -> list[SimilarityResult]:
        if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= _MAX_TOP_K:
            raise ValueError("top_k_out_of_range")
        if not isinstance(query, Sequence) or isinstance(query, (str, bytes)):
            raise ValueError("query_must_be_numeric_sequence")
        if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
            raise ValueError("candidates_must_be_sequence")
        if len(candidates) > _MAX_CANDIDATES:
            raise ValueError("candidate_count_exceeded")

        query_values = self._vector(query, expected_dimension=None, field="query")
        if not candidates:
            return []
        if len(query_values) > _MAX_DIMENSIONS:
            raise ValueError("vector_dimension_exceeded")
        if len(candidates) * len(query_values) > _MAX_TOTAL_VECTOR_VALUES:
            raise ValueError("total_vector_values_exceeded")

        query_norm = math.hypot(*query_values)
        scored: list[SimilarityResult] = []
        for index, candidate in enumerate(candidates):
            values = self._vector(
                candidate, expected_dimension=len(query_values), field="candidate"
            )
            norm = math.hypot(*values)
            if query_norm == 0.0 or norm == 0.0:
                score = 0.0
            else:
                score = math.fsum(
                    (left / query_norm) * (right / norm)
                    for left, right in zip(query_values, values)
                )
                score = min(1.0, max(-1.0, score))
            scored.append(SimilarityResult(index=index, score=score))

        scored.sort(key=lambda item: (-item.score, item.index))
        return scored[: min(k, len(scored))]

    @staticmethod
    def _vector(
        values, *, expected_dimension: int | None, field: str
    ) -> tuple[float, ...]:
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            raise ValueError(field + "_must_be_numeric_sequence")
        dimension = len(values)
        if dimension == 0 or dimension > _MAX_DIMENSIONS:
            raise ValueError("vector_dimension_out_of_range")
        if expected_dimension is not None and dimension != expected_dimension:
            raise ValueError("vector_dimension_mismatch")

        normalized: list[float] = []
        for value in values:
            if isinstance(value, bool) or not isinstance(value, Real):
                raise ValueError("vector_values_must_be_real_numbers")
            try:
                number = float(value)
            except (OverflowError, TypeError, ValueError) as exc:
                raise ValueError("vector_values_must_be_finite") from exc
            if not math.isfinite(number):
                raise ValueError("vector_values_must_be_finite")
            normalized.append(number)
        return tuple(normalized)
