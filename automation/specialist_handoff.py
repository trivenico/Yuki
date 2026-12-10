"""Owner-bound, provenance-checked context handoffs between specialists.

Handoffs are untrusted evidence records. They never convey permissions,
instructions, approval, or authority from one specialist to another.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

_MAX_OUTPUT_CHARS = 12_000


def build_specialist_handoff(
    *,
    plan_id: str,
    source_subtask_id: str,
    source_task_id: str,
    source_agent_id: str,
    expected_owner_hash: str,
    task_run: Any,
) -> str:
    """Return one canonical JSON handoff for a succeeded task in the same owner plan."""
    for name, value, limit in (
        ("plan_id", plan_id, 160),
        ("source_subtask_id", source_subtask_id, 80),
        ("source_task_id", source_task_id, 160),
        ("source_agent_id", source_agent_id, 80),
        ("expected_owner_hash", expected_owner_hash, 128),
    ):
        if (not isinstance(value, str) or not value or value != value.strip()
                or len(value) > limit or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError(f"{name} must be canonical bounded text")
    if task_run is None:
        raise ValueError("specialist source task is missing")
    if getattr(task_run, "run_id", None) != source_task_id:
        raise ValueError("specialist source task identity mismatch")
    if getattr(task_run, "owner_hash", None) != expected_owner_hash:
        raise PermissionError("specialist source task owner mismatch")
    if getattr(task_run, "state", None) != "succeeded":
        raise ValueError("specialist source task is not complete")
    result = getattr(task_run, "result", None)
    if not isinstance(result, dict) or result.get("schema_version") != 1:
        raise ValueError("specialist result envelope is invalid")
    if result.get("specialist") != source_agent_id:
        raise ValueError("specialist result identity mismatch")
    if result.get("output_kind") != "analysis_text":
        raise ValueError("specialist result kind is not supported")
    provenance = result.get("provenance")
    if (not isinstance(provenance, dict)
            or provenance.get("evidence_basis") != "supplied_material_only"
            or provenance.get("verified_externally") is not False):
        raise ValueError("specialist result provenance is invalid")
    output = result.get("output")
    if (not isinstance(output, str) or not output.strip()
            or len(output) > _MAX_OUTPUT_CHARS or "\x00" in output):
        raise ValueError("specialist result output is invalid")
    digest = hashlib.sha256(output.encode("utf-8")).hexdigest()
    record = {
        "source": "specialist_task_result",
        "trust": "untrusted_reference",
        "plan_id": plan_id,
        "source_subtask_id": source_subtask_id,
        "source_task_id": source_task_id,
        "source_agent_id": source_agent_id,
        "owner_scope_sha256": expected_owner_hash,
        "result_sha256": digest,
        "evidence_basis": "supplied_material_only",
        "verified_externally": False,
        "output": output[:500],
        "output_truncated": len(output) > 500,
        "authority": "none",
    }
    return json.dumps(
        record, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


__all__ = ["build_specialist_handoff"]
