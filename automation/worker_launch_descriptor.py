"""Strict, non-secret launch descriptors for future spawned specialist workers.

A descriptor is data, not executable configuration. It intentionally excludes
callables, import paths, credentials, database handles, task claims and payloads.
The parent remains authoritative for all task and authorization operations.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

_PROTOCOL_VERSION = 1
_MAX_DESCRIPTOR_BYTES = 16_384
_MAX_SPECIALISTS = 64
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_FIELDS = frozenset({
    "protocol_version",
    "worker_id",
    "instance_id",
    "runtime_profile_id",
    "resource_profile_id",
    "specialist_ids",
    "manifest_digests",
    "startup_timeout_ms",
})


class WorkerLaunchDescriptorError(ValueError):
    """Raised when a worker launch descriptor is invalid or unsafe."""


def _validate_identifier(value: Any, field: str) -> None:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise WorkerLaunchDescriptorError(field + "_invalid")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise WorkerLaunchDescriptorError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise WorkerLaunchDescriptorError("non_finite_json_number")


def _validate_json_nesting(value: Any) -> None:
    """Reject pathological JSON shape without recursive Python traversal."""
    stack = [(value, 0)]
    visited = 0
    while stack:
        current, depth = stack.pop()
        visited += 1
        if depth > 16 or visited > 2_048:
            raise WorkerLaunchDescriptorError("descriptor_json_invalid")
        if type(current) is dict:
            stack.extend((child, depth + 1) for child in current.values())
        elif type(current) is list:
            stack.extend((child, depth + 1) for child in current)


@dataclass(frozen=True)
class WorkerLaunchDescriptor:
    """Immutable, bounded description of an approved worker runtime profile.

    Manifest digests are SHA-256 pins keyed by specialist ID. The descriptor
    contains no authority-bearing secrets; the parent must broker every task
    operation and reauthorize it against current owner, claim and policy state.
    """

    worker_id: str
    instance_id: str
    runtime_profile_id: str
    resource_profile_id: str
    specialist_ids: tuple[str, ...]
    manifest_digests: tuple[tuple[str, str], ...]
    startup_timeout_ms: int = 15_000
    protocol_version: int = _PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if type(self.protocol_version) is not int or self.protocol_version != _PROTOCOL_VERSION:
            raise WorkerLaunchDescriptorError("protocol_version_unsupported")
        _validate_identifier(self.worker_id, "worker_id")
        _validate_identifier(self.instance_id, "instance_id")
        _validate_identifier(self.runtime_profile_id, "runtime_profile_id")
        _validate_identifier(self.resource_profile_id, "resource_profile_id")

        if not isinstance(self.specialist_ids, tuple) or not 1 <= len(self.specialist_ids) <= _MAX_SPECIALISTS:
            raise WorkerLaunchDescriptorError("specialist_ids_invalid")
        for specialist_id in self.specialist_ids:
            _validate_identifier(specialist_id, "specialist_id")
        if len(set(self.specialist_ids)) != len(self.specialist_ids):
            raise WorkerLaunchDescriptorError("specialist_ids_duplicate")

        if not isinstance(self.manifest_digests, tuple):
            raise WorkerLaunchDescriptorError("manifest_digests_invalid")
        pins: dict[str, str] = {}
        for item in self.manifest_digests:
            if not isinstance(item, tuple) or len(item) != 2:
                raise WorkerLaunchDescriptorError("manifest_pin_invalid")
            specialist_id, digest = item
            _validate_identifier(specialist_id, "manifest_specialist_id")
            if specialist_id in pins:
                raise WorkerLaunchDescriptorError("manifest_specialist_duplicate")
            if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
                raise WorkerLaunchDescriptorError("manifest_digest_invalid")
            pins[specialist_id] = digest
        if set(pins) != set(self.specialist_ids):
            raise WorkerLaunchDescriptorError("manifest_pins_mismatch")

        if (type(self.startup_timeout_ms) is not int
                or not 100 <= self.startup_timeout_ms <= 300_000):
            raise WorkerLaunchDescriptorError("startup_timeout_ms_out_of_range")

    def to_bytes(self) -> bytes:
        """Serialize to canonical JSON, enforcing the wire-size ceiling."""
        payload = {
            "protocol_version": self.protocol_version,
            "worker_id": self.worker_id,
            "instance_id": self.instance_id,
            "runtime_profile_id": self.runtime_profile_id,
            "resource_profile_id": self.resource_profile_id,
            "specialist_ids": list(self.specialist_ids),
            "manifest_digests": dict(sorted(self.manifest_digests)),
            "startup_timeout_ms": self.startup_timeout_ms,
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
        if len(encoded) > _MAX_DESCRIPTOR_BYTES:
            raise WorkerLaunchDescriptorError("descriptor_too_large")
        return encoded

    @classmethod
    def from_bytes(cls, encoded: bytes) -> "WorkerLaunchDescriptor":
        """Parse only the exact schema; reject duplicate and unknown fields."""
        if not isinstance(encoded, bytes):
            raise WorkerLaunchDescriptorError("descriptor_type_invalid")
        if not encoded or len(encoded) > _MAX_DESCRIPTOR_BYTES:
            raise WorkerLaunchDescriptorError("descriptor_size_invalid")
        try:
            payload = json.loads(
                encoded.decode("utf-8"),
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_constant,
            )
        except WorkerLaunchDescriptorError:
            raise
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise WorkerLaunchDescriptorError("descriptor_json_invalid") from None

        _validate_json_nesting(payload)
        if not isinstance(payload, dict) or frozenset(payload) != _FIELDS:
            raise WorkerLaunchDescriptorError("descriptor_fields_invalid")
        specialist_ids = payload["specialist_ids"]
        manifest_digests = payload["manifest_digests"]
        if not isinstance(specialist_ids, list):
            raise WorkerLaunchDescriptorError("specialist_ids_invalid")
        if not isinstance(manifest_digests, dict):
            raise WorkerLaunchDescriptorError("manifest_digests_invalid")
        if any(not isinstance(item, str) for item in specialist_ids):
            raise WorkerLaunchDescriptorError("specialist_ids_invalid")
        if any(not isinstance(key, str) or not isinstance(value, str)
               for key, value in manifest_digests.items()):
            raise WorkerLaunchDescriptorError("manifest_digests_invalid")

        return cls(
            worker_id=payload["worker_id"],
            instance_id=payload["instance_id"],
            runtime_profile_id=payload["runtime_profile_id"],
            resource_profile_id=payload["resource_profile_id"],
            specialist_ids=tuple(specialist_ids),
            manifest_digests=tuple(sorted(manifest_digests.items())),
            startup_timeout_ms=payload["startup_timeout_ms"],
            protocol_version=payload["protocol_version"],
        )

    def digest(self) -> str:
        """Return the SHA-256 digest used to bind authenticated readiness."""
        return hashlib.sha256(self.to_bytes()).hexdigest()
