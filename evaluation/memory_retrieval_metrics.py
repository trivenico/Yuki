"""Deterministic retrieval metrics using synthetic, non-sensitive evaluation data."""
from __future__ import annotations

import math
from collections.abc import Sequence


def retrieval_metrics(
    ranked_ids: Sequence[str], relevant_ids: set[str], *, k: int = 10,
) -> dict[str, float]:
    """Return precision@k, recall@k, reciprocal rank and binary nDCG@k."""
    if isinstance(ranked_ids, (str, bytes)) or not isinstance(ranked_ids, Sequence):
        raise ValueError("ranked_ids_must_be_sequence")
    if any(not isinstance(item, str) or not item for item in ranked_ids):
        raise ValueError("ranked_ids_invalid")
    if not isinstance(relevant_ids, set) or any(
        not isinstance(item, str) or not item for item in relevant_ids
    ):
        raise ValueError("relevant_ids_invalid")
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 100:
        raise ValueError("k_out_of_bounds")
    if len(set(ranked_ids)) != len(ranked_ids):
        raise ValueError("ranked_ids_must_be_unique")

    selected = list(ranked_ids[:k])
    hits = [item in relevant_ids for item in selected]
    hit_count = sum(hits)
    precision = hit_count / k
    recall = hit_count / len(relevant_ids) if relevant_ids else 0.0
    reciprocal_rank = next((1.0 / (i + 1) for i, hit in enumerate(hits) if hit), 0.0)
    dcg = sum(1.0 / math.log2(i + 2) for i, hit in enumerate(hits) if hit)
    ideal_hits = min(len(relevant_ids), k)
    ideal_dcg = sum(1.0 / math.log2(i + 2) for i in range(ideal_hits))
    return {
        "precision_at_k": precision,
        "recall_at_k": recall,
        "reciprocal_rank": reciprocal_rank,
        "ndcg_at_k": dcg / ideal_dcg if ideal_dcg else 0.0,
    }
