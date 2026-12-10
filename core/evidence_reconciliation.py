"""Deterministic reconciliation for explicitly keyed cross-source evidence.

Only records sharing an application-supplied claim key are compared. Conflicts
are surfaced, never resolved by timestamp or retrieval order.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from core.temporal_evidence import validate_temporal_evidence

_KEY = re.compile(r"[a-z][a-z0-9_.-]{0,127}")
_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def reconcile_evidence(records: Sequence[Mapping[str, Any]], *, max_records: int = 2000) -> list[dict[str, Any]]:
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
        if set(record) - {"claim_key", "claim_value", "source", "text", "temporal_evidence", "source_record_id", "source_sequence"}:
            raise ValueError("evidence record contains unsupported fields")
        key, value, source, text = (record.get("claim_key"), record.get("claim_value"), record.get("source"), record.get("text"))
        if not isinstance(key, str) or _KEY.fullmatch(key) is None:
            raise ValueError("claim_key must be a canonical identifier")
        if not isinstance(source, str) or _SOURCE.fullmatch(source) is None:
            raise ValueError("source must be a canonical identifier")
        if not isinstance(value, str) or not value.strip() or len(value) > 4000:
            raise ValueError("claim_value must be bounded non-empty text")
        if not isinstance(text, str) or not text.strip() or len(text) > 32000:
            raise ValueError("evidence text must be bounded non-empty text")
        normalized = unicodedata.normalize("NFC", " ".join(unicodedata.normalize("NFC", value).casefold().split()))
        item = {"claim_key": key, "claim_value": value.strip(), "source": source, "text": text.strip()}
        if "temporal_evidence" in record:
            temporal = validate_temporal_evidence(record["temporal_evidence"])
            if temporal["source"] != source:
                raise ValueError("temporal_evidence source must match the evidence source")
            item["temporal_evidence"] = temporal
        if "source_record_id" in record or "source_sequence" in record:
            record_id = record.get("source_record_id")
            sequence = record.get("source_sequence")
            if (
                not isinstance(record_id, str) or not record_id.strip()
                or len(record_id) > 128 or record_id != record_id.strip()
                or any(ord(char) < 32 or ord(char) == 127 for char in record_id)
                or ("source_sequence" in record and (type(sequence) is not int or sequence < 1))
                or ("source_sequence" in record and "source_record_id" not in record)
            ):
                raise ValueError("source record provenance requires a bounded identifier and, when supplied, a positive sequence")
            item["source_record_id"] = record_id
            if "source_sequence" in record:
                item["source_sequence"] = sequence
        prepared.append(item)
        values[key][normalized].append(index)
    for alternatives in values.values():
        conflict = len(alternatives) > 1
        for indexes in alternatives.values():
            for index in indexes:
                prepared[index]["conflict_status"] = "conflicting" if conflict else "consistent_with_supplied_evidence"
                prepared[index]["conflict_alternative_count"] = len(alternatives) - 1
                prepared[index]["conflict_resolution"] = "none_selected" if conflict else "not_required"
    return prepared


__all__ = ["reconcile_evidence"]
