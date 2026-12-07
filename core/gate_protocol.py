"""Strict, dependency-free primitives for gate protocol v1.

These helpers validate encoding and authenticate bytes; they do not establish
peer identity, process identity, exec observation, or sandbox isolation.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import struct
from typing import Any


PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 16 * 1024
MAX_JSON_DEPTH = 8
_NONCE_RE = re.compile(r"[0-9a-f]{64}\Z")
_MESSAGE_TYPES = frozenset({"challenge", "ready", "authorization", "release_ack"})
_KDF_INFO = b"Yuki gate protocol v1 session MAC"


class GateProtocolError(ValueError):
    """Malformed, unsupported, or unauthenticated gate protocol data."""


def _validate_json_value(value: Any, *, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise GateProtocolError("JSON nesting exceeds protocol limit")
    if value is None or type(value) in (bool, int, str):
        if type(value) is str:
            try:
                encoded = value.encode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise GateProtocolError("JSON string is not valid Unicode") from exc
            if "\x00" in value or len(encoded) > MAX_FRAME_BYTES:
                raise GateProtocolError("JSON string exceeds protocol limits")
        if type(value) is int and not -(2**63) <= value < 2**63:
            raise GateProtocolError("JSON integer exceeds protocol limits")
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise GateProtocolError("non-finite JSON numbers are forbidden")
        raise GateProtocolError("floating-point values are forbidden in canonical protocol data")
    if type(value) is list:
        if len(value) > 4096:
            raise GateProtocolError("JSON array exceeds protocol limits")
        for item in value:
            _validate_json_value(item, depth=depth + 1)
        return
    if type(value) is dict:
        if len(value) > 256:
            raise GateProtocolError("JSON object exceeds protocol limits")
        for key, item in value.items():
            if type(key) is not str or not key or "\x00" in key:
                raise GateProtocolError("JSON object keys must be non-empty strings")
            _validate_json_value(item, depth=depth + 1)
        return
    raise GateProtocolError("unsupported canonical JSON value")


def canonical_json_bytes(value: Any) -> bytes:
    """Encode a bounded JSON value deterministically, rejecting floats."""
    _validate_json_value(value)
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8", errors="strict")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise GateProtocolError("value cannot be canonically encoded") from exc
    if not encoded or len(encoded) > MAX_FRAME_BYTES:
        raise GateProtocolError("canonical JSON exceeds frame limit")
    return encoded


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise GateProtocolError("duplicate JSON object key")
        result[key] = value
    return result


def _check_depth(value: Any, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise GateProtocolError("JSON nesting exceeds protocol limit")
    if type(value) is dict:
        for item in value.values():
            _check_depth(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _check_depth(item, depth + 1)


def decode_canonical_json(data: bytes) -> Any:
    """Decode strict UTF-8 JSON with duplicate-key and resource-limit checks."""
    if type(data) is not bytes or not data or len(data) > MAX_FRAME_BYTES:
        raise GateProtocolError("JSON payload is empty or exceeds frame limit")
    try:
        value = json.loads(
            data.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_object,
            parse_constant=lambda _value: (_ for _ in ()).throw(
                GateProtocolError("non-finite JSON numbers are forbidden")
            ),
        )
        _check_depth(value)
        _validate_json_value(value)
    except GateProtocolError:
        raise
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise GateProtocolError("invalid JSON payload") from exc
    if type(value) is not dict:
        raise GateProtocolError("protocol JSON root must be an object")
    if canonical_json_bytes(value) != data:
        raise GateProtocolError("JSON payload is not in canonical encoding")
    return value


def encode_frame(value: Any) -> bytes:
    """Encode one length-prefixed protocol frame."""
    payload = canonical_json_bytes(value)
    return struct.pack("!I", len(payload)) + payload


def decode_frame(frame: bytes) -> dict[str, Any]:
    """Decode exactly one complete frame; reject trailing or truncated bytes."""
    if type(frame) is not bytes or len(frame) < 5:
        raise GateProtocolError("truncated protocol frame")
    size = struct.unpack("!I", frame[:4])[0]
    if size == 0 or size > MAX_FRAME_BYTES:
        raise GateProtocolError("invalid protocol frame length")
    if len(frame) < size + 4:
        raise GateProtocolError("truncated protocol frame payload")
    if len(frame) > size + 4:
        raise GateProtocolError("protocol frame contains trailing bytes")
    value = decode_canonical_json(frame[4:])
    if type(value) is not dict:
        raise GateProtocolError("protocol frame root must be an object")
    return value


def validate_envelope(value: Any, *, expected_sequence: int | None = None) -> dict[str, Any]:
    """Validate the common v1 envelope; message-specific body validation is separate."""
    if type(value) is not dict or set(value) != {
        "version", "type", "run_nonce", "sequence", "body",
    }:
        raise GateProtocolError("protocol envelope has missing or unknown fields")
    if type(value["version"]) is not int or value["version"] != PROTOCOL_VERSION:
        raise GateProtocolError("unsupported protocol version")
    if type(value["type"]) is not str or value["type"] not in _MESSAGE_TYPES:
        raise GateProtocolError("unsupported protocol message type")
    if type(value["run_nonce"]) is not str or not _NONCE_RE.fullmatch(value["run_nonce"]):
        raise GateProtocolError("invalid run nonce")
    if type(value["sequence"]) is not int or not 0 <= value["sequence"] < 2**31:
        raise GateProtocolError("invalid message sequence")
    if expected_sequence is not None and value["sequence"] != expected_sequence:
        raise GateProtocolError("unexpected message sequence")
    if type(value["body"]) is not dict:
        raise GateProtocolError("protocol message body must be an object")
    _validate_json_value(value)
    return value


def derive_session_key(secret: bytes, *, nonce: bytes) -> bytes:
    """HKDF-SHA-256 extract/expand for a per-run message-authentication key."""
    if type(secret) is not bytes or len(secret) < 32:
        raise GateProtocolError("per-run secret must contain at least 32 bytes")
    if type(nonce) is not bytes or len(nonce) != 32:
        raise GateProtocolError("nonce must contain exactly 32 bytes")
    # RFC 5869 HKDF with a protocol-specific context and one 32-byte output block.
    prk = hmac.new(nonce, secret, hashlib.sha256).digest()
    return hmac.new(prk, _KDF_INFO + b"\x01", hashlib.sha256).digest()


def message_mac(session_key: bytes, message: dict[str, Any]) -> bytes:
    """Return HMAC-SHA-256 over canonical message bytes."""
    if type(session_key) is not bytes or len(session_key) != 32:
        raise GateProtocolError("session key must contain exactly 32 bytes")
    return hmac.new(session_key, canonical_json_bytes(message), hashlib.sha256).digest()


def verify_message_mac(session_key: bytes, message: dict[str, Any], supplied_mac: bytes) -> bool:
    """Constant-time MAC verification; malformed MAC lengths are rejected."""
    if type(supplied_mac) is not bytes or len(supplied_mac) != hashlib.sha256().digest_size:
        return False
    try:
        expected = message_mac(session_key, message)
    except GateProtocolError:
        return False
    return hmac.compare_digest(expected, supplied_mac)
