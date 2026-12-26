"""Read-only, conservative analysis of one owner's saved memories.

Findings are suggestions only. This module never edits, merges, promotes or
deletes source memories; callers must present findings for human review.
"""
from __future__ import annotations

import re
from itertools import islice
from typing import Iterable, Mapping

_TOKEN = re.compile(r"[^\W_]{2,}", flags=re.UNICODE)
_NEGATION = frozenset({"not", "no", "never", "without", "cannot", "can't", "isn't", "aren't", "doesn't", "don't"})
_OPPOSITES = (
    (frozenset({"enable", "enabled", "activate", "active"}), frozenset({"disable", "disabled", "deactivate", "inactive"})),
    (frozenset({"allow", "allowed", "permit", "permitted"}), frozenset({"deny", "denied", "forbid", "forbidden"})),
    (frozenset({"available", "supported", "true", "yes"}), frozenset({"unavailable", "unsupported", "false", "no"})),
)


def analyze_memories(
    entries: Iterable[Mapping[str, object]], *, limit: int = 50,
    min_overlap: float | None = None, contradictions_only: bool = False,
) -> list[dict]:
    """Return bounded duplicate/conflict candidates without exposing memory text.

    Optional contradiction filtering and overlap thresholds support the
    conversation adapter without changing the existing insights API.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("memory_insight_limit_invalid")
    if min_overlap is not None and (
        isinstance(min_overlap, bool) or not isinstance(min_overlap, (int, float))
        or not __import__("math").isfinite(min_overlap) or not 0.0 <= min_overlap <= 1.0
    ):
        raise ValueError("memory_insight_overlap_invalid")
    if type(contradictions_only) is not bool:
        raise ValueError("memory_insight_filter_invalid")
    records = list(islice(entries, 51))
    if len(records) > 50:
        raise ValueError("memory_insight_candidate_limit_exceeded")
    findings: list[dict] = []
    for index, left in enumerate(records):
        left_id, left_text = left.get("id"), left.get("text")
        if not isinstance(left_id, str) or not isinstance(left_text, str):
            raise ValueError("memory_insight_record_invalid")
        left_normalized = " ".join(left_text.casefold().split())
        left_tokens = set(_TOKEN.findall(left_normalized))
        for right in records[index + 1:]:
            right_id, right_text = right.get("id"), right.get("text")
            if not isinstance(right_id, str) or not isinstance(right_text, str):
                raise ValueError("memory_insight_record_invalid")
            right_normalized = " ".join(right_text.casefold().split())
            right_tokens = set(_TOKEN.findall(right_normalized))
            union = left_tokens | right_tokens
            overlap = len(left_tokens & right_tokens) / len(union) if union else 0.0
            kind, confidence, explanation = None, 0.0, ""
            if left_normalized == right_normalized:
                kind, confidence = "exact_duplicate", 1.0
                explanation = "Normalized memory text is identical."
            else:
                opposed = any(
                    (left_tokens & positive and right_tokens & negative)
                    or (left_tokens & negative and right_tokens & positive)
                    for positive, negative in _OPPOSITES
                )
                negation_differs = bool(left_tokens & _NEGATION) != bool(right_tokens & _NEGATION)
                is_contradiction = (
                    (opposed or negation_differs)
                    and overlap >= min_overlap
                ) if min_overlap is not None else (
                    opposed or (negation_differs and overlap >= 0.35)
                )
                if is_contradiction:
                    kind, confidence = "possible_contradiction", round(min(0.95, max(0.55, overlap + 0.25)), 4)
                    explanation = "Shared terminology with opposing terms or negation; review context and dates."
                    signals = (
                        (["opposing_terms"] if opposed else [])
                        + (["negation_mismatch"] if negation_differs else [])
                    )
                elif overlap >= 0.85:
                    kind, confidence = "possible_duplicate", round(overlap, 4)
                    explanation = "High lexical overlap; review provenance before consolidation."
            if kind and (not contradictions_only or kind == "possible_contradiction"):
                findings.append({
                    "kind": kind, "confidence": confidence,
                    "left_memory_id": left_id, "right_memory_id": right_id,
                    "signals": signals if kind == "possible_contradiction" else [],
                    "explanation": explanation, "requires_human_review": True,
                })
    findings.sort(key=lambda item: (item["confidence"], item["kind"]), reverse=True)
    return findings[:limit]
