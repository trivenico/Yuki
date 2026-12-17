"""Stable contracts for optional numerical compute backends.

The Python implementation is the deterministic CPU reference. Accelerated
backends must preserve these validation and ordering semantics.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence


@dataclass(frozen=True, slots=True)
class SimilarityResult:
    """Candidate index and cosine similarity score."""

    index: int
    score: float


class SimilarityBackend(Protocol):
    """Contract for bounded vector similarity implementations."""

    def top_k_cosine(
        self,
        query: Sequence[float],
        candidates: Sequence[Sequence[float]],
        *,
        k: int,
    ) -> list[SimilarityResult]:
        """Return the highest-scoring candidate indexes in deterministic order."""
        ...
