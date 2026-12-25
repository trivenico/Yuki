"""Authenticated, bounded JSON envelopes for specialist-worker IPC.

This module provides message integrity, direction binding, peer identity, and
per-instance sequence replay rejection. Use separate random keys and separate
authenticator instances for child-to-parent and parent-to-child traffic. It does
not provide confidentiality, key exchange, OS sandboxing, authorization for
requested operations, or a transport. Hosts must provision keys out-of-band
and authorize every decoded request.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import re
from threading import RLock
from typing import Any

_PROTOCOL_VERSION = 1
_MAX_MESSAGE_BYTES = 65_536
_MIN_KEY_BYTES = 32
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_OPERATION = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ALLOWED_OPERATIONS = frozenset({
    "ready", "heartbeat", "task_result", "tool_request", "worker_stopped", "error",
})
_ENVELOPE_KEYS = frozenset({
    "protocol_version", "worker_id", "instance_id", "sequence",
    "direction", "operation", "payload", "mac",
})
_DIRECTIONS = frozenset({"child_to_parent", "parent_to_child"})


class WorkerIPCError(ValueError):
    """Raised when a worker IPC message is invalid or unauthenticated."""


@dataclass(frozen=True)
class WorkerIPCMessage:
    worker_id: str
    instance_id: str
    sequence: int
    operation: str
    payload: dict[str, Any]
    direction: str
    protocol_version: int = _PROTOCOL_VERSION


class WorkerIPCAuthenticator:
    """Encode and verify messages for one worker using a host-provisioned key.

    Sequence numbers must increase strictly for each (worker_id, instance_id).
    The caller should create a fresh instance_id and fresh random key for each
    child launch. This object is intended to be owned by the receiving parent.
    """

    def __init__(
        self, key: bytes, *, direction: str, max_instances: int = 1024,
        expected_worker_id: str | None = None,
        expected_instance_id: str | None = None,
    ) -> None:
        if not isinstance(key, bytes) or len(key) < _MIN_KEY_BYTES:
            raise ValueError("worker_ipc_key_too_short")
        if not isinstance(direction, str) or direction not in _DIRECTIONS:
            raise ValueError("worker_ipc_direction_invalid")
        if type(max_instances) is not int or not 1 <= max_instances <= 65_536:
            raise ValueError("worker_ipc_max_instances_out_of_range")
        if (expected_worker_id is None) != (expected_instance_id is None):
            raise ValueError("worker_ipc_expected_identity_incomplete")
        if expected_worker_id is not None:
            _validate_identity(expected_worker_id, expected_instance_id)
        self._key = key
        self._direction = direction
        self._max_instances = max_instances
        # Optional exact-child pinning is recommended for one-child channels.
        # Multi-child receivers must still authorize the returned identity.
        self._expected_worker_id = expected_worker_id
        self._expected_instance_id = expected_instance_id
        self._last_sequence: dict[tuple[str, str], int] = {}
        self._lock = RLock()

    def encode(
        self, *, worker_id: str, instance_id: str, sequence: int,
        operation: str, payload: dict[str, Any],
    ) -> bytes:
        _validate_identity(worker_id, instance_id)
        self._validate_expected_identity(worker_id, instance_id)
        _validate_sequence(sequence)
        _validate_operation(operation)
        _validate_payload(payload)
        unsigned = {
            "protocol_version": _PROTOCOL_VERSION,
            "worker_id": worker_id,
            "instance_id": instance_id,
            "sequence": sequence,
            "direction": self._direction,
            "operation": operation,
            "payload": payload,
        }
        canonical = _canonical_json(unsigned)
        mac = hmac.new(self._key, canonical, hashlib.sha256).hexdigest()
        envelope = dict(unsigned)
        envelope["mac"] = mac
        encoded = _canonical_json(envelope)
        if len(encoded) > _MAX_MESSAGE_BYTES:
            raise WorkerIPCError("message_too_large")
        return encoded

    def decode_and_accept(self, message: bytes | bytearray) -> WorkerIPCMessage:
        if not isinstance(message, (bytes, bytearray)):
            raise WorkerIPCError("message_type_invalid")
        # Bound mutable caller-owned buffers before copying them. This keeps
        # oversized IPC input from forcing an avoidable allocation.
        if len(message) > _MAX_MESSAGE_BYTES:
            raise WorkerIPCError("message_too_large")
        raw = bytes(message)
        try:
            value = json.loads(
                raw.decode("utf-8", errors="strict"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except WorkerIPCError:
            raise
        except (UnicodeError, json.JSONDecodeError, RecursionError, TypeError, ValueError):
            raise WorkerIPCError("message_json_invalid") from None
        if not isinstance(value, dict) or frozenset(value) != _ENVELOPE_KEYS:
            raise WorkerIPCError("message_fields_invalid")

        worker_id = value["worker_id"]
        instance_id = value["instance_id"]
        sequence = value["sequence"]
        direction = value["direction"]
        operation = value["operation"]
        payload = value["payload"]
        mac = value["mac"]
        _validate_identity(worker_id, instance_id)
        self._validate_expected_identity(worker_id, instance_id)
        _validate_sequence(sequence)
        if (not isinstance(direction, str) or direction not in _DIRECTIONS
                or direction != self._direction):
            raise WorkerIPCError("message_direction_invalid")
        _validate_operation(operation)
        _validate_payload(payload)
        if type(value["protocol_version"]) is not int or value["protocol_version"] != _PROTOCOL_VERSION:
            raise WorkerIPCError("protocol_version_unsupported")
        if not isinstance(mac, str) or not re.fullmatch(r"[a-f0-9]{64}", mac):
            raise WorkerIPCError("message_mac_invalid")

        unsigned = {key: value[key] for key in (
            "protocol_version", "worker_id", "instance_id", "sequence",
            "direction", "operation", "payload",
        )}
        expected = hmac.new(self._key, _canonical_json(unsigned), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, expected):
            raise WorkerIPCError("message_authentication_failed")

        identity = (worker_id, instance_id)
        with self._lock:
            previous = self._last_sequence.get(identity)
            if previous is None and len(self._last_sequence) >= self._max_instances:
                raise WorkerIPCError("message_instance_capacity_exceeded")
            if previous is not None and sequence <= previous:
                raise WorkerIPCError("message_replayed_or_out_of_order")
            self._last_sequence[identity] = sequence

        return WorkerIPCMessage(
            worker_id=worker_id,
            instance_id=instance_id,
            sequence=sequence,
            operation=operation,
            payload=payload,
            direction=direction,
        )

    def _validate_expected_identity(self, worker_id: str, instance_id: str) -> None:
        if (self._expected_worker_id is not None
                and (worker_id != self._expected_worker_id
                     or instance_id != self._expected_instance_id)):
            raise WorkerIPCError("message_peer_identity_mismatch")

    def forget_instance(self, *, worker_id: str, instance_id: str) -> bool:
        """Release replay state after the host has conclusively reaped a child."""
        _validate_identity(worker_id, instance_id)
        with self._lock:
            return self._last_sequence.pop((worker_id, instance_id), None) is not None


def _canonical_json(value: Any) -> bytes:
    _validate_json_tree(value)
    try:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("utf-8", errors="strict")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise WorkerIPCError("message_payload_not_json") from None
    if len(encoded) > _MAX_MESSAGE_BYTES:
        raise WorkerIPCError("message_too_large")
    return encoded


def _validate_json_tree(value: Any) -> None:
    """Reject Python-only values and pathological trees before serialization."""
    pending = [(value, 0)]
    visited = 0
    while pending:
        current, depth = pending.pop()
        visited += 1
        if visited > 10_000 or depth > 32:
            raise WorkerIPCError("message_payload_complexity_exceeded")
        if current is None or type(current) in (bool, int):
            continue
        if isinstance(current, str):
            _validate_unicode_scalar_string(current)
            continue
        if type(current) is float:
            if current != current or current in (float("inf"), float("-inf")):
                raise WorkerIPCError("message_payload_not_json")
            continue
        if type(current) is list:
            pending.extend((item, depth + 1) for item in current)
            continue
        if type(current) is dict:
            for key, item in current.items():
                if not isinstance(key, str):
                    raise WorkerIPCError("message_payload_key_invalid")
                _validate_unicode_scalar_string(key)
                pending.append((item, depth + 1))
            continue
        raise WorkerIPCError("message_payload_not_json")


def _validate_unicode_scalar_string(value: str) -> None:
    """Reject lone UTF-16 surrogates that are not Unicode scalar values."""
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise WorkerIPCError("message_payload_unicode_invalid")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise WorkerIPCError("message_duplicate_key")
        result[key] = value
    return result


def _reject_constant(_value: str) -> None:
    raise WorkerIPCError("message_constant_invalid")


def _validate_identity(worker_id: object, instance_id: object) -> None:
    if not isinstance(worker_id, str) or not _IDENTIFIER.fullmatch(worker_id):
        raise WorkerIPCError("worker_id_invalid")
    if not isinstance(instance_id, str) or not _IDENTIFIER.fullmatch(instance_id):
        raise WorkerIPCError("instance_id_invalid")


def _validate_sequence(sequence: object) -> None:
    if type(sequence) is not int or not 1 <= sequence <= 2**63 - 1:
        raise WorkerIPCError("message_sequence_invalid")


def _validate_operation(operation: object) -> None:
    if (not isinstance(operation, str) or not _OPERATION.fullmatch(operation)
            or operation not in _ALLOWED_OPERATIONS):
        raise WorkerIPCError("message_operation_invalid")


def _validate_payload(payload: object) -> None:
    if not isinstance(payload, dict):
        raise WorkerIPCError("message_payload_invalid")
    _canonical_json(payload)
