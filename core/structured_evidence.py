"""Adapters for explicitly structured claims emitted by trusted application schemas.

No natural-language claim extraction occurs here. Claim identity is supplied by
the source record and is never inferred from prose, timestamps, or retrieval order.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from collections.abc import Mapping, Sequence
from typing import Any

from core.evidence_reconciliation import reconcile_evidence

_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_TEMPORAL_FIELDS = {
    "contract", "source", "source_event_at", "record_created_at",
    "record_updated_at", "as_of", "age_basis", "age_seconds",
    "freshness", "interpretation",
}
_TEMPORAL_BASES = {
    "source_event_time", "record_updated_at", "record_created_at",
    "process_monotonic_elapsed", "unknown",
}


def _validate_temporal_evidence(value: Any) -> dict[str, Any]:
    """Accept only the versioned, bounded temporal provenance contract."""
    if not isinstance(value, Mapping) or set(value) != _TEMPORAL_FIELDS:
        raise ValueError("temporal_evidence must match the complete v1 contract")
    if value.get("contract") != "yuki.temporal-evidence.v1":
        raise ValueError("temporal_evidence contract version is unsupported")
    source = value.get("source")
    if not isinstance(source, str) or _SOURCE.fullmatch(source) is None:
        raise ValueError("temporal_evidence source is not canonical")
    for field in ("source_event_at", "record_created_at", "record_updated_at", "as_of"):
        stamp = value.get(field)
        if stamp is not None:
            if not isinstance(stamp, str) or not stamp.strip() or len(stamp) > 64:
                raise ValueError(f"temporal_evidence {field} is invalid")
            try:
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"temporal_evidence {field} is invalid") from exc
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError(f"temporal_evidence {field} must include a timezone")
    basis = value.get("age_basis")
    if basis not in _TEMPORAL_BASES:
        raise ValueError("temporal_evidence age_basis is unsupported")
    age = value.get("age_seconds")
    if age is not None and (type(age) is not int or age < 0):
        raise ValueError("temporal_evidence age_seconds must be a non-negative integer or null")
    if value.get("freshness") != "not_inferred":
        raise ValueError("temporal_evidence cannot assert factual freshness")
    if value.get("interpretation") != "timestamps_and_elapsed_age_describe_provenance_or_retention_not_truth":
        raise ValueError("temporal_evidence interpretation is unsupported")
    canonical = {field: value[field] for field in (
        "contract", "source", "source_event_at", "record_created_at",
        "record_updated_at", "as_of", "age_basis", "age_seconds",
        "freshness", "interpretation",
    )}
    if len(json.dumps(canonical, ensure_ascii=False, separators=(",", ":"), allow_nan=False)) > 2_048:
        raise ValueError("temporal_evidence exceeds its size limit")
    return canonical



def normalize_source_claims(source: str, claims: Sequence[Mapping[str, Any]], *, max_claims: int = 32) -> list[dict[str, Any]]:
    """Validate an explicit provider claim list and attach its trusted source label."""
    if not isinstance(source, str) or _SOURCE.fullmatch(source) is None:
        raise ValueError("source must be a canonical bounded identifier")
    if type(max_claims) is not int or not 1 <= max_claims <= 32:
        raise ValueError("max_claims must be between 1 and 32")
    if not isinstance(claims, (list, tuple)) or len(claims) > max_claims:
        raise ValueError("claims must be a bounded list or tuple")
    normalized = []
    for claim in claims:
        if not isinstance(claim, Mapping):
            raise ValueError("claims must contain mappings")
        if set(claim) - {"claim_key", "claim_value", "text", "temporal_evidence"}:
            raise ValueError("claim contains unsupported fields")
        item = {"claim_key": claim.get("claim_key"), "claim_value": claim.get("claim_value"), "text": claim.get("text"), "source": source}
        if "temporal_evidence" in claim:
            item["temporal_evidence"] = _validate_temporal_evidence(claim["temporal_evidence"])
        normalized.append(item)
    return reconcile_evidence(normalized, max_records=max_claims) if normalized else []


__all__ = ["normalize_source_claims"]
