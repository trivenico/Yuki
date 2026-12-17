"""Conservative contradiction detection for explicitly structured memory claims.

This module detects incompatible values for the same normalized subject and
predicate. It does not infer truth, overwrite memories, or choose a winner.
Callers must extract/confirm structured claims before invoking it.
"""
from __future__ import annotations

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
        buckets[(subject, predicate)].append({
            "id": claim_id,
            "subject": str(claim["subject"]).strip(),
            "predicate": str(claim["predicate"]).strip(),
            "value": str(claim["value"]).strip(),
            "normalized_value": value,
            "provenance": claim.get("provenance"),
            "created_at": claim.get("created_at"),
            "updated_at": claim.get("updated_at"),
            "_key": (subject, predicate),
        })

    conflicts: list[dict[str, Any]] = []
    for key, grouped in buckets.items():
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
