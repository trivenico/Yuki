"""Canonical provenance envelopes for durable task-plan step results."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def build_step_result_record(
    *, task_id: str, step_id: str, plan_digest: str,
    result: Mapping[str, Any], origin: str,
    actor_id: str | None = None, resolution_reference: str | None = None,
    max_bytes: int = 16_384,
) -> dict[str, Any]:
    """Wrap bounded untrusted result data with execution/recovery provenance."""
    if not isinstance(result, Mapping):
        raise ValueError("task-plan step result must be an object")
    encoded = _canonical_json(dict(result))
    if len(encoded.encode("utf-8")) > max(1, max_bytes - 1024):
        raise ValueError("task-plan step result exceeds its byte budget")
    if origin not in {"handler_execution", "operator_recovery"}:
        raise ValueError("unsupported task-plan result origin")
    if not all(isinstance(v, str) and v.strip() for v in (task_id, step_id, plan_digest)):
        raise ValueError("task-plan result identity is invalid")
    provenance: dict[str, Any] = {"origin": origin, "trust": "untrusted_data"}
    if origin == "operator_recovery":
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise ValueError("recovered task-plan result requires an actor identity")
        if not isinstance(resolution_reference, str) or not resolution_reference.strip():
            raise ValueError("recovered task-plan result requires a resolution reference")
        provenance.update({"actor_id": actor_id, "resolution_reference": resolution_reference})
    elif actor_id is not None or resolution_reference is not None:
        raise ValueError("handler result cannot carry operator recovery identity")
    record = {
        "schema_version": 1,
        "task_id": task_id,
        "step_id": step_id,
        "plan_digest": plan_digest,
        "result_sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        "provenance": provenance,
        "result": json.loads(encoded),
    }
    if len(_canonical_json(record).encode("utf-8")) > 16_384:
        raise ValueError("task-plan result envelope exceeds the TaskStore checkpoint limit")
    return record


def validate_step_result_record(
    record: Any, *, task_id: str, step_id: str, plan_digest: str,
    max_bytes: int = 16_384,
) -> dict[str, Any]:
    """Validate exact identity, provenance shape, size and result digest."""
    required = {"schema_version", "task_id", "step_id", "plan_digest",
                "result_sha256", "provenance", "result"}
    if not isinstance(record, Mapping) or set(record) != required:
        raise ValueError("stored task-plan step result envelope is malformed")
    if not isinstance(plan_digest, str) or re.fullmatch(r"[0-9a-f]{64}", plan_digest) is None:
        raise ValueError("task-plan digest must be a canonical SHA-256 value")
    if (type(record["schema_version"]) is not int or record["schema_version"] != 1
            or record["task_id"] != task_id or record["step_id"] != step_id
            or record["plan_digest"] != plan_digest):
        raise ValueError("stored task-plan step result identity mismatch")
    provenance = record["provenance"]
    if not isinstance(provenance, Mapping) or provenance.get("trust") != "untrusted_data":
        raise ValueError("stored task-plan result provenance is invalid")
    origin = provenance.get("origin")
    if origin == "handler_execution":
        if set(provenance) != {"origin", "trust"}:
            raise ValueError("handler result provenance contains unsupported fields")
    elif origin == "operator_recovery":
        if (set(provenance) != {"origin", "trust", "actor_id", "resolution_reference"}
                or not isinstance(provenance.get("actor_id"), str)
                or not provenance["actor_id"].strip()
                or not isinstance(provenance.get("resolution_reference"), str)
                or not provenance["resolution_reference"].strip()):
            raise ValueError("recovery result provenance is invalid")
    else:
        raise ValueError("stored task-plan result origin is unsupported")
    encoded = _canonical_json(record["result"])
    if len(encoded.encode("utf-8")) > max(1, max_bytes - 1024):
        raise ValueError("stored task-plan step result exceeds its byte budget")
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    if record["result_sha256"] != digest:
        raise ValueError("stored task-plan step result digest mismatch")
    normalized = json.loads(_canonical_json(dict(record)))
    if len(_canonical_json(normalized).encode("utf-8")) > 16_384:
        raise ValueError("stored task-plan result envelope exceeds its checkpoint limit")
    return normalized


def validate_step_result_projection(
    records: Any, *, task_id: str, omitted_step_ids: Any,
    max_total_bytes: int = 4_000,
) -> dict[str, dict[str, Any]]:
    """Validate the bounded terminal projection while retaining omission metadata."""
    if not isinstance(records, Mapping) or len(records) > 32:
        raise ValueError("task-plan result projection must be a bounded object")
    if not isinstance(omitted_step_ids, list) or len(omitted_step_ids) > 32:
        raise ValueError("task-plan omitted step identifiers are malformed")
    if any(not isinstance(item, str) or not item.strip() for item in omitted_step_ids):
        raise ValueError("task-plan omitted step identifiers are malformed")
    if len(set(omitted_step_ids)) != len(omitted_step_ids):
        raise ValueError("task-plan omitted step identifiers must be unique")
    normalized: dict[str, dict[str, Any]] = {}
    plan_digest: str | None = None
    total = 0
    for step_id, record in records.items():
        if not isinstance(step_id, str) or not step_id.strip() or step_id in omitted_step_ids:
            raise ValueError("task-plan result projection step identity is invalid")
        if not isinstance(record, Mapping):
            raise ValueError("task-plan result projection record is malformed")
        current_digest = record.get("plan_digest")
        if plan_digest is None:
            plan_digest = current_digest
        elif current_digest != plan_digest:
            raise ValueError("task-plan result projection mixes plan identities")
        validated = validate_step_result_record(
            record, task_id=task_id, step_id=step_id, plan_digest=current_digest,
        )
        size = len(_canonical_json(validated).encode("utf-8"))
        total += size
        if total > max_total_bytes:
            raise ValueError("task-plan result projection exceeds its aggregate budget")
        normalized[step_id] = validated
    return normalized
