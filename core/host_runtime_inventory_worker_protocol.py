"""Versioned, bounded protocol between the host agent and inventory reader.

This protocol carries identity only; it never accepts commands, paths, URLs,
module names, credentials, or collector configuration.
"""
from __future__ import annotations

import json
import re
import struct
from collections.abc import Mapping
from typing import Any

from core.host_runtime_inventory import RuntimeInventoryError

MAX_FRAME_BYTES = 32_768
_HEADER = struct.Struct("!I")
_REQUEST_FIELDS = {
    "operation", "request_id", "task_id", "worker_id", "container_id",
    "image_ref", "spec_id",
}
_RESPONSE_FIELDS = {
    "operation", "request_id", "runtime_versions", "installed_dependencies",
}
_REQUEST_OPERATION = "runtime_inventory.collect.v1"
_RESPONSE_OPERATION = "runtime_inventory.result.v1"
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
_IMAGE_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@+-]{0,511}@sha256:[0-9a-f]{64}")
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{22,128}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _canonical_frame(value: Mapping[str, Any]) -> bytes:
    try:
        body = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RuntimeInventoryError("inventory worker message is not canonical JSON.") from exc
    if not 2 <= len(body) <= MAX_FRAME_BYTES:
        raise RuntimeInventoryError("inventory worker message exceeds its frame limit.")
    return _HEADER.pack(len(body)) + body


def decode_frame(frame: bytes) -> dict[str, Any]:
    """Decode exactly one complete frame; reject truncation and trailing bytes."""
    if type(frame) is not bytes or len(frame) < _HEADER.size + 2:
        raise RuntimeInventoryError("inventory worker frame is truncated.")
    length = _HEADER.unpack(frame[:_HEADER.size])[0]
    if not 2 <= length <= MAX_FRAME_BYTES or len(frame) != _HEADER.size + length:
        raise RuntimeInventoryError("inventory worker frame length is invalid.")
    try:
        value = json.loads(
            frame[_HEADER.size:].decode("ascii"),
            object_pairs_hook=_reject_duplicate_keys,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise RuntimeInventoryError("inventory worker frame contains invalid JSON.") from exc
    if type(value) is not dict:
        raise RuntimeInventoryError("inventory worker message must be a JSON object.")
    return value


def encode_request(
    *, request_id: str, task_id: str, worker_id: str, container_id: str,
    image_ref: str, spec_id: str,
) -> bytes:
    fields = {
        "operation": _REQUEST_OPERATION,
        "request_id": request_id,
        "task_id": task_id,
        "worker_id": worker_id,
        "container_id": container_id,
        "image_ref": image_ref,
        "spec_id": spec_id,
    }
    if set(fields) != _REQUEST_FIELDS:
        raise RuntimeInventoryError("inventory worker request schema is invalid.")
    if type(request_id) is not str or not _REQUEST_ID.fullmatch(request_id):
        raise RuntimeInventoryError("inventory worker request ID is invalid.")
    for name in ("task_id", "worker_id", "spec_id"):
        value = fields[name]
        if (type(value) is not str or not value or len(value) > 512
                or any(ord(char) < 32 for char in value)):
            raise RuntimeInventoryError("inventory worker request identity is invalid.")
    if type(container_id) is not str or not _CONTAINER_ID.fullmatch(container_id):
        raise RuntimeInventoryError("inventory worker container ID is invalid.")
    if type(image_ref) is not str or not _IMAGE_REF.fullmatch(image_ref):
        raise RuntimeInventoryError("inventory worker image reference is not digest-pinned.")
    return _canonical_frame(fields)


def encode_response(*, request_id: str, runtime_versions: Mapping[str, str],
                    installed_dependencies: Mapping[str, str]) -> bytes:
    if type(request_id) is not str or not _REQUEST_ID.fullmatch(request_id):
        raise RuntimeInventoryError("inventory worker response request ID is invalid.")
    sections = (runtime_versions, installed_dependencies)
    for section in sections:
        if not isinstance(section, Mapping) or len(section) > 4096:
            raise RuntimeInventoryError("inventory worker inventory section is invalid.")
        if any(type(key) is not str or type(value) is not str or not key or not value
               or len(key) > 256 or len(value) > 512
               or any(ord(char) < 32 for char in key + value)
               for key, value in section.items()):
            raise RuntimeInventoryError("inventory worker inventory entry is invalid.")
    return _canonical_frame({
        "operation": _RESPONSE_OPERATION,
        "request_id": request_id,
        "runtime_versions": dict(runtime_versions),
        "installed_dependencies": dict(installed_dependencies),
    })


def decode_response(frame: bytes, *, expected_request_id: str) -> dict[str, dict[str, str]]:
    value = decode_frame(frame)
    if (set(value) != _RESPONSE_FIELDS
            or value.get("operation") != _RESPONSE_OPERATION
            or value.get("request_id") != expected_request_id):
        raise RuntimeInventoryError("inventory worker response schema or correlation is invalid.")
    result = {}
    for name in ("runtime_versions", "installed_dependencies"):
        section = value[name]
        if type(section) is not dict or len(section) > 4096:
            raise RuntimeInventoryError("inventory worker response section is invalid.")
        if any(type(key) is not str or type(item) is not str or not key or not item
               or len(key) > 256 or len(item) > 512
               or any(ord(char) < 32 for char in key + item)
               for key, item in section.items()):
            raise RuntimeInventoryError("inventory worker response entry is invalid.")
        result[name] = section
    return result
