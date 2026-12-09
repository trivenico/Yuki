"""Shared provenance contract for temporal evidence across Brain context sources.
Missing source times remain unknown; elapsed retention age never establishes factual freshness.
"""
from __future__ import annotations
from datetime import datetime, timezone
import re
from typing import Any

def _utc(value: str | datetime | None, field: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        if not value or len(value) > 64:
            raise ValueError(f"{field} must be a bounded ISO-8601 timestamp")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{field} must be a valid ISO-8601 timestamp") from exc
    else:
        raise ValueError(f"{field} must be a datetime, ISO-8601 string, or None")
    try:
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"{field} must include a timezone")
        return parsed.astimezone(timezone.utc).isoformat()
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{field} is outside the supported UTC timestamp range") from exc

def build_temporal_evidence(source: str, *, as_of: str | datetime | None = None, event_at: str | datetime | None = None, created_at: str | datetime | None = None, updated_at: str | datetime | None = None, elapsed_age_seconds: int | None = None) -> dict[str, Any]:
    """Return uniform temporal provenance without asserting current truth."""
    if not isinstance(source, str) or _SOURCE.fullmatch(source) is None: raise ValueError("source must be a canonical lowercase identifier")
    if elapsed_age_seconds is not None and (type(elapsed_age_seconds) is not int or elapsed_age_seconds < 0): raise ValueError("elapsed_age_seconds must be a non-negative integer")
    a, e, c, u = (_utc(as_of, "as_of"), _utc(event_at, "event_at"), _utc(created_at, "created_at"), _utc(updated_at, "updated_at"))
    if c and u and u < c: raise ValueError("updated_at must not precede created_at")
    basis, age = ("source_event_time", None) if e else ("record_updated_at", None) if u else ("record_created_at", None) if c else ("process_monotonic_elapsed", elapsed_age_seconds) if elapsed_age_seconds is not None else ("unknown", None)
    return {"contract":"yuki.temporal-evidence.v1","source":source,"source_event_at":e,"record_created_at":c,"record_updated_at":u,"as_of":a,"age_basis":basis,"age_seconds":age,"freshness":"not_inferred","interpretation":"timestamps_and_elapsed_age_describe_provenance_or_retention_not_truth"}


_FIELDS = {
    "contract", "source", "source_event_at", "record_created_at",
    "record_updated_at", "as_of", "age_basis", "age_seconds",
    "freshness", "interpretation",
}
_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_INTERPRETATION = "timestamps_and_elapsed_age_describe_provenance_or_retention_not_truth"


def validate_temporal_evidence(value: Any) -> dict[str, Any]:
    """Validate and copy the complete canonical v1 provenance record."""
    from collections.abc import Mapping
    import json

    if not isinstance(value, Mapping) or set(value) != _FIELDS:
        raise ValueError("temporal_evidence must match the complete v1 contract")
    if value["contract"] != "yuki.temporal-evidence.v1":
        raise ValueError("temporal_evidence contract version is unsupported")
    source = value["source"]
    if not isinstance(source, str) or _SOURCE.fullmatch(source) is None:
        raise ValueError("temporal_evidence source is not canonical")
    parsed = {}
    for field in ("source_event_at", "record_created_at", "record_updated_at", "as_of"):
        stamp = value[field]
        if stamp is None:
            parsed[field] = None
            continue
        if not isinstance(stamp, str) or not stamp.strip() or len(stamp) > 64:
            raise ValueError(f"temporal_evidence {field} is invalid")
        try:
            instant = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"temporal_evidence {field} is invalid") from exc
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError(f"temporal_evidence {field} must include a timezone")
        try:
            canonical = instant.astimezone(timezone.utc).isoformat()
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"temporal_evidence {field} is outside the supported UTC timestamp range") from exc
        if stamp != canonical:
            raise ValueError(f"temporal_evidence {field} must use canonical UTC format")
        parsed[field] = instant
    created, updated = parsed["record_created_at"], parsed["record_updated_at"]
    if created and updated and updated < created:
        raise ValueError("temporal_evidence update time predates creation")
    basis = value["age_basis"]
    expected_basis = (
        "source_event_time" if parsed["source_event_at"] is not None
        else "record_updated_at" if updated is not None
        else "record_created_at" if created is not None
        else "process_monotonic_elapsed" if value["age_seconds"] is not None
        else "unknown"
    )
    if basis != expected_basis:
        raise ValueError("temporal_evidence age_basis conflicts with supplied timestamps")
    age = value["age_seconds"]
    if age is not None and (type(age) is not int or age < 0):
        raise ValueError("temporal_evidence age_seconds must be a non-negative integer or null")
    if (age is not None) != (basis == "process_monotonic_elapsed"):
        raise ValueError("temporal_evidence age_seconds must exist only for monotonic elapsed age")
    if value["freshness"] != "not_inferred" or value["interpretation"] != _INTERPRETATION:
        raise ValueError("temporal_evidence cannot assert factual freshness or unsupported interpretation")
    canonical = {field: value[field] for field in (
        "contract", "source", "source_event_at", "record_created_at",
        "record_updated_at", "as_of", "age_basis", "age_seconds",
        "freshness", "interpretation",
    )}
    if len(json.dumps(canonical, ensure_ascii=False, separators=(",", ":"), allow_nan=False)) > 2_048:
        raise ValueError("temporal_evidence exceeds its size limit")
    return canonical


__all__ = ["build_temporal_evidence", "validate_temporal_evidence"]
