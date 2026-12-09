"""Shared provenance contract for temporal evidence across Brain context sources.
Missing source times remain unknown; elapsed retention age never establishes factual freshness.
"""
from __future__ import annotations
from datetime import datetime, timezone
from typing import Any

def _utc(value: str | datetime | None, field: str) -> str | None:
    if value is None: return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None: raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat()

def build_temporal_evidence(source: str, *, as_of: str | datetime | None = None, event_at: str | datetime | None = None, created_at: str | datetime | None = None, updated_at: str | datetime | None = None, elapsed_age_seconds: int | None = None) -> dict[str, Any]:
    """Return uniform temporal provenance without asserting current truth."""
    if not isinstance(source, str) or not source or len(source) > 64: raise ValueError("source must be a non-empty bounded label")
    if elapsed_age_seconds is not None and (type(elapsed_age_seconds) is not int or elapsed_age_seconds < 0): raise ValueError("elapsed_age_seconds must be a non-negative integer")
    a, e, c, u = (_utc(as_of, "as_of"), _utc(event_at, "event_at"), _utc(created_at, "created_at"), _utc(updated_at, "updated_at"))
    if c and u and u < c: raise ValueError("updated_at must not precede created_at")
    basis, age = ("source_event_time", None) if e else ("record_updated_at", None) if u else ("record_created_at", None) if c else ("process_monotonic_elapsed", elapsed_age_seconds) if elapsed_age_seconds is not None else ("unknown", None)
    return {"contract":"yuki.temporal-evidence.v1","source":source,"source_event_at":e,"record_created_at":c,"record_updated_at":u,"as_of":a,"age_basis":basis,"age_seconds":age,"freshness":"not_inferred","interpretation":"timestamps_and_elapsed_age_describe_provenance_or_retention_not_truth"}

__all__ = ["build_temporal_evidence"]
