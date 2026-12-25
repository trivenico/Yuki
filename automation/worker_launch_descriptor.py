"""Strict, non-secret launch descriptors for isolated specialist workers.

Serialization boundary only: this module does not start processes, reconstruct
runtimes, authenticate IPC, or make the worker runtime production-ready.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any

_PROTOCOL_VERSION = 1
_MAX_DESCRIPTOR_BYTES = 16_384
_MAX_SPECIALISTS = 32
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_PROFILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_TOP_LEVEL_KEYS = frozenset({
    "protocol_version", "deployment_id", "worker_id", "runtime_profile",
    "resource_policy", "startup_timeout_ms", "specialists",
})
_PIN_KEYS = frozenset({"agent_id", "version", "digest"})


class WorkerLaunchDescriptorError(ValueError):
    """Raised when an untrusted launch descriptor violates the protocol."""


@dataclass(frozen=True)
class SpecialistManifestPin:
    agent_id: str
    version: str
    digest: str

    def to_dict(self) -> dict[str, str]:
        return {"agent_id": self.agent_id, "version": self.version, "digest": self.digest}


@dataclass(frozen=True)
class WorkerLaunchDescriptor:
    """Immutable launch metadata; deliberately contains no authority or secrets."""

    deployment_id: str
    worker_id: str
    runtime_profile: str
    resource_policy: str
    startup_timeout_ms: int
    specialists: tuple[SpecialistManifestPin, ...]
    protocol_version: int = _PROTOCOL_VERSION

    def __post_init__(self) -> None:
        _validate_identifier(self.deployment_id, "deployment_id")
        _validate_identifier(self.worker_id, "worker_id")
        _validate_profile(self.runtime_profile, "runtime_profile")
        _validate_profile(self.resource_policy, "resource_policy")
        if type(self.protocol_version) is not int or self.protocol_version != _PROTOCOL_VERSION:
            raise WorkerLaunchDescriptorError("protocol_version_unsupported")
        if type(self.startup_timeout_ms) is not int or not 100 <= self.startup_timeout_ms <= 300_000:
            raise WorkerLaunchDescriptorError("startup_timeout_ms_out_of_range")
        if not isinstance(self.specialists, tuple) or not 1 <= len(self.specialists) <= _MAX_SPECIALISTS:
            raise WorkerLaunchDescriptorError("specialists_count_out_of_range")
        seen: set[str] = set()
        for pin in self.specialists:
            if not isinstance(pin, SpecialistManifestPin):
                raise WorkerLaunchDescriptorError("specialist_pin_invalid")
            _validate_identifier(pin.agent_id, "agent_id")
            if pin.agent_id in seen:
                raise WorkerLaunchDescriptorError("specialist_agent_id_duplicate")
            seen.add(pin.agent_id)
            if not isinstance(pin.version, str) or not _VERSION.fullmatch(pin.version):
                raise WorkerLaunchDescriptorError("specialist_version_invalid")
            if not isinstance(pin.digest, str) or not _DIGEST.fullmatch(pin.digest):
                raise WorkerLaunchDescriptorError("specialist_digest_invalid")

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol_version": self.protocol_version,
            "deployment_id": self.deployment_id,
            "worker_id": self.worker_id,
            "runtime_profile": self.runtime_profile,
            "resource_policy": self.resource_policy,
            "startup_timeout_ms": self.startup_timeout_ms,
            "specialists": [pin.to_dict() for pin in self.specialists],
        }

    def to_json(self) -> str:
        encoded = json.dumps(
            self.to_dict(), sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        )
        if len(encoded.encode("utf-8")) > _MAX_DESCRIPTOR_BYTES:
            raise WorkerLaunchDescriptorError("descriptor_too_large")
        return encoded

    @classmethod
    def from_json(cls, payload: str | bytes | bytearray) -> "WorkerLaunchDescriptor":
        if isinstance(payload, (bytes, bytearray)):
            # Check the caller-owned buffer before copying it. Otherwise a huge
            # bytearray can force an unbounded allocation before the size gate.
            if len(payload) > _MAX_DESCRIPTOR_BYTES:
                raise WorkerLaunchDescriptorError("descriptor_too_large")
            try:
                raw = bytes(payload).decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                raise WorkerLaunchDescriptorError("descriptor_encoding_invalid") from None
        elif isinstance(payload, str):
            # UTF-8 uses at least one byte per code point, so this cheap bound
            # rejects oversized strings before allocating an encoded copy.
            if len(payload) > _MAX_DESCRIPTOR_BYTES:
                raise WorkerLaunchDescriptorError("descriptor_too_large")
            raw = payload
        else:
            raise WorkerLaunchDescriptorError("descriptor_type_invalid")
        try:
            encoded_size = len(raw.encode("utf-8", errors="strict"))
        except UnicodeEncodeError:
            raise WorkerLaunchDescriptorError("descriptor_encoding_invalid") from None
        if encoded_size > _MAX_DESCRIPTOR_BYTES:
            raise WorkerLaunchDescriptorError("descriptor_too_large")

        def reject_constant(_value: str) -> None:
            raise WorkerLaunchDescriptorError("descriptor_constant_invalid")

        def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise WorkerLaunchDescriptorError("descriptor_duplicate_key")
                result[key] = value
            return result

        try:
            value = json.loads(
                raw, object_pairs_hook=unique_object, parse_constant=reject_constant,
            )
        except WorkerLaunchDescriptorError:
            raise
        except (json.JSONDecodeError, UnicodeError, TypeError, ValueError, RecursionError):
            # The byte limit does not bound JSON nesting depth. Normalize parser
            # recursion failures so hostile descriptors fail closed consistently.
            raise WorkerLaunchDescriptorError("descriptor_json_invalid") from None
        if not isinstance(value, dict) or frozenset(value) != _TOP_LEVEL_KEYS:
            raise WorkerLaunchDescriptorError("descriptor_fields_invalid")
        pins = value.get("specialists")
        if not isinstance(pins, list):
            raise WorkerLaunchDescriptorError("specialists_invalid")
        parsed_pins: list[SpecialistManifestPin] = []
        for item in pins:
            if not isinstance(item, dict) or frozenset(item) != _PIN_KEYS:
                raise WorkerLaunchDescriptorError("specialist_pin_fields_invalid")
            parsed_pins.append(SpecialistManifestPin(
                agent_id=item["agent_id"], version=item["version"], digest=item["digest"],
            ))
        return cls(
            protocol_version=value["protocol_version"],
            deployment_id=value["deployment_id"],
            worker_id=value["worker_id"],
            runtime_profile=value["runtime_profile"],
            resource_policy=value["resource_policy"],
            startup_timeout_ms=value["startup_timeout_ms"],
            specialists=tuple(parsed_pins),
        )


def _validate_identifier(value: object, field: str) -> None:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise WorkerLaunchDescriptorError(field + "_invalid")


def _validate_profile(value: object, field: str) -> None:
    if not isinstance(value, str) or not _PROFILE.fullmatch(value):
        raise WorkerLaunchDescriptorError(field + "_invalid")
