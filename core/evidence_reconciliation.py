"""Deterministic reconciliation for explicitly keyed cross-source evidence.

Only records sharing an application-supplied claim key are compared. Conflicts
are surfaced, never resolved by timestamp or retrieval order.
"""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

_KEY = re.compile(r"[a-z][a-z0-9_.-]{0,127}")
_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_MAX_TEMPORAL_BYTES = 16_384
_MAX_TEMPORAL_NODES = 256
_MAX_TEMPORAL_DEPTH = 6


def _normalize_temporal_evidence(value: Any) -> dict[str, Any]:
    """Copy bounded JSON metadata; reject opaque objects and pathological trees."""
    if not isinstance(value, Mapping):
        raise ValueError("temporal_evidence must be a JSON object")

    remaining = [_MAX_TEMPORAL_NODES]

    def normalize(item: Any, depth: int) -> Any:
        remaining[0] -= 1
        if remaining[0] < 0 or depth > _MAX_TEMPORAL_DEPTH:
            raise ValueError("temporal_evidence exceeds its structural limit")
        if item is None or isinstance(item, (str, bool)):
            if isinstance(item, str) and len(item) > 4000:
                raise ValueError("temporal_evidence string exceeds its limit")
            return item
        if isinstance(item, int) and not isinstance(item, bool):
            if not -(2**63) <= item < 2**63:
                raise ValueError("temporal_evidence integer exceeds its limit")
            return item
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("temporal_evidence numbers must be finite")
            return item
        if isinstance(item, Mapping):
            if len(item) > 64:
                raise ValueError("temporal_evidence object exceeds its member limit")
            result: dict[str, Any] = {}
            for key, child in item.items():
                if not isinstance(key, str) or not key or len(key) > 128:
                    raise ValueError("temporal_evidence keys must be bounded strings")
                result[key] = normalize(child, depth + 1)
            return result
        if isinstance(item, (list, tuple)):
            if len(item) > 64:
                raise ValueError("temporal_evidence array exceeds its item limit")
            return [normalize(child, depth + 1) for child in item]
        raise ValueError("temporal_evidence must contain only JSON values")

    normalized = normalize(value, 0)
    try:
        encoded = json.dumps(
            normalized, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ValueError("temporal_evidence must be valid UTF-8 JSON") from exc
    if len(encoded) > _MAX_TEMPORAL_BYTES:
        raise ValueError("temporal_evidence exceeds its encoded size limit")
    return normalized


def reconcile_evidence(
    records: Sequence[Mapping[str, Any]], *, max_records: int = 2000
) -> list[dict[str, Any]]:
    """Return every evidence record with explicit same-key conflict metadata.

    Required fields are claim_key, claim_value, source, and text. Values are
    compared after whitespace/case normalization; original values are retained.
    No record is discarded and no winner is selected.
    """
    if not isinstance(records, (list, tuple)):
        raise TypeError("records must be a list or tuple")
    if type(max_records) is not int or not 1 <= max_records <= 2000:
        raise ValueError("max_records must be between 1 and 2000")
    if len(records) > max_records:
        raise ValueError("evidence record count exceeds its configured limit")

    prepared: list[dict[str, Any]] = []
    values: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            raise ValueError("evidence records must be mappings")
        key, value, source, text = (
            record.get("claim_key"),
            record.get("claim_value"),
            record.get("source"),
            record.get("text"),
        )
        if not isinstance(key, str) or _KEY.fullmatch(key) is None:
            raise ValueError("claim_key must be a canonical identifier")
        if not isinstance(source, str) or _SOURCE.fullmatch(source) is None:
            raise ValueError("source must be a canonical identifier")
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            raise ValueError("claim_value must be bounded non-empty text")
        if not isinstance(text, str) or not text.strip() or len(text) > 32000:
            raise ValueError("evidence text must be bounded non-empty text")

        normalized = " ".join(value.casefold().split())
        item = {
            "claim_key": key,
            "claim_value": value.strip(),
            "source": source,
            "text": text.strip(),
        }
        if "temporal_evidence" in record:
            item["temporal_evidence"] = _normalize_temporal_evidence(
                record["temporal_evidence"]
            )
        prepared.append(item)
        values[key][normalized].append(index)

    for alternatives in values.values():
        conflict = len(alternatives) > 1
        for indexes in alternatives.values():
            for index in indexes:
                prepared[index]["conflict_status"] = (
                    "conflicting"
                    if conflict
                    else "consistent_with_supplied_evidence"
                )
                prepared[index]["conflict_alternative_count"] = len(alternatives) - 1
                prepared[index]["conflict_resolution"] = (
                    "none_selected" if conflict else "not_required"
                )
    return prepared


__all__ = ["reconcile_evidence"]
