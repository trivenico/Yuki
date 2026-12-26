"""Deterministic conflict detection for replicated Yuki memory records.

This module is deliberately storage- and transport-independent. It never picks a
winner from timestamps or sequence numbers alone: concurrent edits are retained
as conflicts until a trusted caller resolves them.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json


class MemoryConflictError(ValueError):
    """Raised when a memory version is malformed or inconsistent."""


@dataclass(frozen=True)
class MemoryVersion:
    memory_id: str
    version_id: str
    origin_id: str
    sequence: int
    text: str
    category: str = "note"
    parent_version_id: str | None = None

    def validate(self) -> "MemoryVersion":
        fields = (("memory_id", self.memory_id, 200),
                  ("version_id", self.version_id, 200),
                  ("origin_id", self.origin_id, 128))
        for name, value, maximum in fields:
            if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
                raise MemoryConflictError(f"{name} must be non-empty bounded text.")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 1:
            raise MemoryConflictError("sequence must be a positive integer.")
        if not isinstance(self.text, str) or not self.text.strip() or len(self.text) > 4000 or "\x00" in self.text:
            raise MemoryConflictError("text must contain 1-4000 characters.")
        if not isinstance(self.category, str) or self.category not in {"note", "preference", "lesson"}:
            raise MemoryConflictError("unsupported memory category.")
        if self.parent_version_id is not None and (
            not isinstance(self.parent_version_id, str)
            or not self.parent_version_id.strip()
            or len(self.parent_version_id) > 200
            or "\x00" in self.parent_version_id
        ):
            raise MemoryConflictError("parent_version_id must be non-empty bounded text when supplied.")
        if self.parent_version_id == self.version_id:
            raise MemoryConflictError("a version cannot be its own parent.")
        return self


@dataclass(frozen=True)
class MemoryReconciliation:
    status: str
    memory_id: str
    versions: tuple[MemoryVersion, ...]
    conflict_id: str | None = None


def version_fingerprint(version: MemoryVersion) -> str:
    """Return a stable digest over all semantically relevant version fields."""
    version.validate()
    payload = {
        "memory_id": version.memory_id,
        "version_id": version.version_id,
        "origin_id": version.origin_id,
        "sequence": version.sequence,
        "text": version.text,
        "category": version.category,
        "parent_version_id": version.parent_version_id,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def reconcile_memory_versions(local: MemoryVersion, incoming: MemoryVersion) -> MemoryReconciliation:
    """Classify two versions without discarding either side of a conflict.

    A direct parent reference proves a sequential relationship. Missing or
    ambiguous ancestry is treated conservatively as a conflict.
    """
    local.validate()
    incoming.validate()
    if local.memory_id != incoming.memory_id:
        raise MemoryConflictError("cannot reconcile different memory IDs")

    if version_fingerprint(local) == version_fingerprint(incoming):
        return MemoryReconciliation("identical", local.memory_id, (local,))

    if incoming.parent_version_id == local.version_id:
        return MemoryReconciliation("incoming_is_child", local.memory_id, (local, incoming))
    if local.parent_version_id == incoming.version_id:
        return MemoryReconciliation("local_is_child", local.memory_id, (incoming, local))

    fingerprints = sorted((version_fingerprint(local), version_fingerprint(incoming)))
    conflict_material = json.dumps([local.memory_id, fingerprints], separators=(",", ":"))
    conflict_id = hashlib.sha256(conflict_material.encode("utf-8")).hexdigest()
    versions = tuple(sorted((local, incoming), key=lambda item: (item.origin_id, item.sequence, item.version_id)))
    return MemoryReconciliation("conflict", local.memory_id, versions, conflict_id)
