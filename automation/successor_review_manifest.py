"""Canonical, versioned successor-review manifest normalization and hashing.

The digest binds the complete reviewer contract, not merely its evidence
reference list. Callers must obtain manifest entries from trusted server-side
records before hashing or comparing them.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Iterable

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_MAX_CRITERIA = 20
_MAX_STATEMENT = 1000


class SuccessorManifestError(ValueError):
    """A successor review manifest is malformed or inconsistent."""


def normalize_manifest(entries: Iterable[tuple]) -> tuple[tuple[str, str, str, str], ...]:
    """Validate and deterministically order criterion/evidence contracts."""
    if isinstance(entries, (str, bytes)):
        raise SuccessorManifestError("manifest must be a sequence of four-field entries")
    try:
        values = tuple(entries)
    except TypeError as exc:
        raise SuccessorManifestError("manifest must be iterable") from exc
    if not 1 <= len(values) <= _MAX_CRITERIA:
        raise SuccessorManifestError("manifest must contain 1-20 criteria")
    normalized = []
    for entry in values:
        if not isinstance(entry, (tuple, list)) or len(entry) != 4:
            raise SuccessorManifestError("each manifest entry must contain four fields")
        criterion_id, evidence_ref, expected_sha256, acceptance_statement = entry
        if not isinstance(criterion_id, str) or not _ID.fullmatch(criterion_id):
            raise SuccessorManifestError("criterion ID is invalid")
        if not isinstance(evidence_ref, str) or not _ID.fullmatch(evidence_ref):
            raise SuccessorManifestError("evidence reference is invalid")
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
            raise SuccessorManifestError("expected evidence digest must be lowercase SHA-256")
        if (
            not isinstance(acceptance_statement, str)
            or not acceptance_statement.strip()
            or len(acceptance_statement) > _MAX_STATEMENT
            or "\x00" in acceptance_statement
            or any(ord(ch) < 32 and ch not in "\n\t" for ch in acceptance_statement)
        ):
            raise SuccessorManifestError("acceptance statement is invalid")
        normalized.append((criterion_id, evidence_ref, expected_sha256, acceptance_statement))
    if len({row[0] for row in normalized}) != len(normalized):
        raise SuccessorManifestError("criterion IDs must be unique")
    return tuple(sorted(normalized))


def canonical_manifest_digest(*, binding: dict, manifest: Iterable[tuple]) -> str:
    """Hash stable metadata and the entire normalized reviewer contract.

    binding is trusted proposal metadata (owner, plan, predecessor, reviewer,
    source task, and mission version). It is deliberately required so a
    manifest cannot be transplanted between proposals.
    """
    if not isinstance(binding, dict) or not binding:
        raise SuccessorManifestError("trusted proposal binding is required")
    normalized = normalize_manifest(manifest)
    canonical = json.dumps(
        {
            "schema": "yuki.successor-review-manifest.v1",
            "binding": binding,
            "criteria": [
                {
                    "criterion_id": row[0],
                    "evidence_ref": row[1],
                    "expected_sha256": row[2],
                    "acceptance_statement": row[3],
                }
                for row in normalized
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def proposal_manifest_binding(
    *, owner_id: str, plan_id: str, subtask_id: str,
    executor_agent_id: str, reviewer_agent_id: str,
    evidence_refs: Iterable[str], supersedes_review_id: str,
    supersedes_decision_digest: str, source_task_id: str,
    mission_version: int,
    mission_id: str,
) -> dict:
    """Build the single canonical metadata envelope used by proposal stages."""
    refs = tuple(sorted(evidence_refs))
    return {
        "owner_id": owner_id,
        "plan_id": plan_id,
        "subtask_id": subtask_id,
        "executor_agent_id": executor_agent_id,
        "reviewer_agent_id": reviewer_agent_id,
        "evidence_refs": refs,
        "supersedes_review_id": supersedes_review_id,
        "supersedes_decision_digest": supersedes_decision_digest,
        "source_task_id": source_task_id,
        "mission_version": mission_version,
        "mission_id": mission_id,
    }
