"""Small deterministic metrics for memory retrieval evaluation.

This module deliberately has no model or dataset dependency. Evaluation
fixtures should use synthetic, non-sensitive memories and explicit relevance
labels; never export private owner memory to a benchmark service.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def retrieval_metrics(
    ranked_ids: Sequence[str],
    relevant_ids: set[str],
    *,
    k: int = 10,
) -> dict[str, float]:
    """Return precision@k, recall@k, reciprocal rank, and nDCG@k."""
    if isinstance(ranked_ids, (str, bytes)) or not isinstance(ranked_ids, Sequence):
        raise ValueError("ranked_ids must be a sequence.")
    if any(not isinstance(item, str) or not item for item in ranked_ids):
        raise ValueError("ranked ids must be non-empty strings.")
    if not isinstance(relevant_ids, set) or any(
        not isinstance(item, str) or not item for item in relevant_ids
    ):
        raise ValueError("relevant_ids must be a set of non-empty strings.")
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 100:
        raise ValueError("k must be between 1 and 100.")
    if len(set(ranked_ids)) != len(ranked_ids):
        raise ValueError("ranked_ids must not contain duplicates.")

    selected = list(ranked_ids[:k])
    hits = [item in relevant_ids for item in selected]
    hit_count = sum(hits)
    precision = hit_count / k
    recall = hit_count / len(relevant_ids) if relevant_ids else 0.0
    reciprocal_rank = next(
        (1.0 / (index + 1) for index, hit in enumerate(hits) if hit), 0.0
    )
    dcg = sum(1.0 / __import__("math").log2(index + 2)
              for index, hit in enumerate(hits) if hit)
    ideal_hits = min(len(relevant_ids), k)
    ideal_dcg = sum(1.0 / __import__("math").log2(index + 2)
                    for index in range(ideal_hits))
    ndcg = dcg / ideal_dcg if ideal_dcg else 0.0
    return {
        "precision_at_k": precision,
        "recall_at_k": recall,
        "reciprocal_rank": reciprocal_rank,
        "ndcg_at_k": ndcg,
    }
