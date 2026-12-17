"""Conservative contradiction detection for explicitly structured memory claims.

This module detects incompatible values for the same normalized subject and
predicate. It does not infer truth, overwrite memories, or choose a winner.
Callers must extract/confirm structured claims before invoking it.
"""
from __future__ import annotations

import math
import unicodedata
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any


class MemoryConflictError(ValueError):
    """Raised when a claim is malformed or exceeds detector limits."""


def _canonical(value: str, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise MemoryConflictError(f"{field} must be non-empty text up to 1000 characters.")
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def detect_memory_conflicts(
    claims: Sequence[Mapping[str, Any]], *, max_claims: int = 2000,
    max_conflicts: int = 10000,
) -> list[dict[str, Any]]:
    """Return pairs with same subject/predicate but distinct asserted values.

    Required fields: id, subject, predicate, value. Optional metadata is copied
    through as provenance only. No recency/confidence heuristic suppresses a
    conflict; downstream UI must present both claims for owner resolution.
    """
    if isinstance(claims, (str, bytes)) or not isinstance(claims, Sequence):
        raise MemoryConflictError("claims must be a bounded sequence.")
    if isinstance(max_claims, bool) or not isinstance(max_claims, int) or not 1 <= max_claims <= 5000:
        raise MemoryConflictError("max_claims must be between 1 and 5000.")
    if len(claims) > max_claims:
        raise MemoryConflictError("claim count exceeds configured bound.")
    if (isinstance(max_conflicts, bool) or not isinstance(max_conflicts, int)
            or not 0 <= max_conflicts <= 100000):
        raise MemoryConflictError("max_conflicts must be between 0 and 100000.")

    buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    seen_ids: set[str] = set()
    for claim in claims:
        if not isinstance(claim, Mapping):
            raise MemoryConflictError("each claim must be a mapping.")
        claim_id = claim.get("id")
        if not isinstance(claim_id, str) or not claim_id.strip() or len(claim_id) > 128:
            raise MemoryConflictError("claim id is invalid.")
        if claim_id in seen_ids:
            raise MemoryConflictError("claim IDs must be unique.")
        seen_ids.add(claim_id)
        subject = _canonical(claim.get("subject"), field="subject")
        predicate = _canonical(claim.get("predicate"), field="predicate")
        value = _canonical(claim.get("value"), field="value")
        metadata = {}
        for field in ("provenance", "created_at", "updated_at"):
            value_meta = claim.get(field)
            if value_meta is not None and (
                not isinstance(value_meta, str) or len(value_meta) > 256
            ):
                raise MemoryConflictError(f"{field} must be text up to 256 characters.")
            metadata[field] = value_meta
        confidence = claim.get("confidence")
        if confidence is not None and (
            isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or (isinstance(confidence, float) and not math.isfinite(confidence))
            or not 0.0 <= confidence <= 1.0
        ):
            raise MemoryConflictError("confidence must be a finite number between 0 and 1.")
        buckets[(subject, predicate)].append({
            "id": claim_id,
            "subject": str(claim["subject"]).strip(),
            "predicate": str(claim["predicate"]).strip(),
            "value": str(claim["value"]).strip(),
            "normalized_value": value,
            **metadata,
            "confidence": float(confidence) if confidence is not None else None,
            "_key": (subject, predicate),
        })

    # Preflight the output cardinality before allocating any conflict pairs.
    # For each bucket, count pairs whose normalized values differ.
    conflict_count = 0
    for grouped in buckets.values():
        value_counts: dict[str, int] = defaultdict(int)
        for item in grouped:
            value_counts[item["normalized_value"]] += 1
        size = len(grouped)
        conflict_count += (size * size - sum(count * count for count in value_counts.values())) // 2
        if conflict_count > max_conflicts:
            raise MemoryConflictError("conflict count exceeds configured bound.")

    conflicts: list[dict[str, Any]] = []
    for key, grouped in buckets.items():
        # Stable claim ordering makes pair orientation independent of ingestion order.
        grouped.sort(key=lambda item: item["id"])
        for index, left in enumerate(grouped):
            for right in grouped[index + 1:]:
                if left["normalized_value"] == right["normalized_value"]:
                    continue
                conflicts.append({
                    "subject": left["subject"],
                    "predicate": left["predicate"],
                    "claims": [
                        {k: v for k, v in left.items() if k != "_key"},
                        {k: v for k, v in right.items() if k != "_key"},
                    ],
                    "resolution_required": True,
                    "selected_claim_id": None,
                })
    conflicts.sort(key=lambda item: (
        _canonical(item["subject"], field="subject"),
        _canonical(item["predicate"], field="predicate"),
        item["claims"][0]["id"], item["claims"][1]["id"],
    ))
    return conflicts
