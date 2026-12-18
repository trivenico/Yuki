"""Owner-confirmed decisions for structured memory conflicts.

This module creates validated, append-only decision records. Persistence and
authentication remain the responsibility of the encrypted owner-memory service;
this module never selects a claim or writes memory itself.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4


class MemoryConflictResolutionError(ValueError):
    """Raised when an owner decision is incomplete or inconsistent."""


def build_resolution_record(
    conflict: Mapping[str, Any], *, owner_id: str, decision: str,
    selected_claim_id: str | None = None, reason: str,
    owner_confirmed: bool, expected_claim_ids: tuple[str, str],
    resolved_at: str | None = None,
) -> dict[str, Any]:
    """Build a decision record tied to an exact, previously reviewed claim pair.

    Decisions are acknowledge_both, select_claim, or defer. A selected claim
    is recorded as the owner's choice, not as machine-verified truth. Original
    claims are represented by IDs and are never modified or deleted here.
    """
    if not isinstance(conflict, Mapping):
        raise MemoryConflictResolutionError("conflict must be a mapping.")
    if owner_confirmed is not True:
        raise PermissionError("explicit_owner_confirmation_required")
    if (not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256
            or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)):
        raise MemoryConflictResolutionError("owner_id is invalid.")
    if not isinstance(decision, str) or decision not in {"acknowledge_both", "select_claim", "defer"}:
        raise MemoryConflictResolutionError("unsupported decision.")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise MemoryConflictResolutionError("reason must be 1-1000 characters.")
    claims = conflict.get("claims")
    if not isinstance(claims, list) or len(claims) != 2:
        raise MemoryConflictResolutionError("conflict must contain exactly two claims.")
    ids = tuple(item.get("id") if isinstance(item, Mapping) else None for item in claims)
    if any(not isinstance(value, str) or not value.strip() or len(value) > 128 for value in ids):
        raise MemoryConflictResolutionError("conflict claim IDs are invalid.")
    if (not isinstance(expected_claim_ids, tuple) or len(expected_claim_ids) != 2
            or any(not isinstance(value, str) or not value.strip() or len(value) > 128
                   for value in expected_claim_ids)):
        raise MemoryConflictResolutionError("expected_claim_ids must be an exact two-ID tuple.")
    if len(set(ids)) != 2 or len(set(expected_claim_ids)) != 2:
        raise MemoryConflictResolutionError("conflict claim IDs must be distinct.")
    if set(ids) != set(expected_claim_ids):
        raise MemoryConflictResolutionError("conflict changed since it was reviewed.")
    if decision == "select_claim":
        if selected_claim_id not in ids:
            raise MemoryConflictResolutionError("selected claim must belong to this conflict.")
    elif selected_claim_id is not None:
        raise MemoryConflictResolutionError("selected_claim_id is only valid for select_claim.")

    subject = conflict.get("subject")
    predicate = conflict.get("predicate")
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 1000:
        raise MemoryConflictResolutionError("conflict subject is invalid.")
    if not isinstance(predicate, str) or not predicate.strip() or len(predicate) > 1000:
        raise MemoryConflictResolutionError("conflict predicate is invalid.")
    timestamp = (
        resolved_at if resolved_at is not None
        else datetime.now(timezone.utc).isoformat()
    )
    if not isinstance(timestamp, str) or not timestamp.strip() or len(timestamp) > 64:
        raise MemoryConflictResolutionError("resolved_at is invalid.")
    try:
        parsed_timestamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed_timestamp.tzinfo is None or parsed_timestamp.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
    except (TypeError, ValueError, OverflowError) as exc:
        raise MemoryConflictResolutionError(
            "resolved_at must be a timezone-aware ISO-8601 timestamp."
        ) from exc

    canonical_pair = json.dumps(
        {"subject": subject, "predicate": predicate, "claim_ids": sorted(ids)},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return {
        "resolution_id": uuid4().hex,
        "owner_id": owner_id,
        "conflict_digest": hashlib.sha256(canonical_pair).hexdigest(),
        "subject": subject,
        "predicate": predicate,
        "claim_ids": list(sorted(ids)),
        "decision": decision,
        "selected_claim_id": selected_claim_id,
        "reason": reason.strip(),
        "owner_confirmed": True,
        "resolved_at": timestamp,
        "supersedes_resolution_id": None,
        "schema_version": 1,
    }
