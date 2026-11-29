import hashlib
import hmac
import json
import struct

import pytest

from core.gate_protocol import (
    MAX_FRAME_BYTES,
    GateProtocolError,
    canonical_json_bytes,
    decode_canonical_json,
    decode_frame,
    derive_session_key,
    encode_frame,
    message_mac,
    validate_envelope,
    verify_message_mac,
)


def envelope(**overrides):
    value = {
        "version": 1,
        "type": "ready",
        "run_nonce": "a" * 64,
        "sequence": 0,
        "body": {"build_id": "gate-v1"},
    }
    value.update(overrides)
    return value


def test_canonical_json_is_stable_and_sorted():
    assert canonical_json_bytes({"z": 1, "a": [True, None]}) == b'{"a":[true,null],"z":1}'


@pytest.mark.parametrize("value", [
    {"x": float("nan")},
    {"x": float("inf")},
    {"x": 1.25},
    {"x": object()},
    {"": "empty key"},
    {"x": "nul\x00value"},
])
def test_canonical_json_rejects_unsupported_values(value):
    with pytest.raises(GateProtocolError):
        canonical_json_bytes(value)


def test_canonical_json_rejects_deep_and_oversized_values():
    nested = "leaf"
    for _ in range(10):
        nested = [nested]
    with pytest.raises(GateProtocolError, match="nesting"):
        canonical_json_bytes(nested)
    with pytest.raises(GateProtocolError, match="frame limit"):
        canonical_json_bytes({"payload": "x" * MAX_FRAME_BYTES})


@pytest.mark.parametrize("payload", [
    b'{"a":1,"a":2}',
    b'{ "a":1}',
    b'{"a":NaN}',
    b'{"a":1.0}',
    b"\xff",
    b'[]',
])
def test_decode_canonical_json_rejects_noncanonical_or_invalid_data(payload):
    with pytest.raises(GateProtocolError):
        decode_canonical_json(payload)


def test_frame_round_trip_and_exact_length_validation():
    value = envelope()
    frame = encode_frame(value)
    assert decode_frame(frame) == value
    with pytest.raises(GateProtocolError, match="truncated"):
        decode_frame(frame[:-1])
    with pytest.raises(GateProtocolError, match="trailing bytes"):
        decode_frame(frame + b"extra")
    with pytest.raises(GateProtocolError, match="length"):
        decode_frame(struct.pack("!I", MAX_FRAME_BYTES + 1) + b"x")


@pytest.mark.parametrize("changes", [
    {"version": True},
    {"version": 2},
    {"type": "unknown"},
    {"run_nonce": "A" * 64},
    {"run_nonce": "a" * 63},
    {"sequence": True},
    {"sequence": -1},
    {"body": []},
    {"unexpected": 1},
])
def test_envelope_rejects_invalid_fields(changes):
    with pytest.raises(GateProtocolError):
        validate_envelope(envelope(**changes))


def test_envelope_checks_expected_sequence():
    assert validate_envelope(envelope(), expected_sequence=0)["type"] == "ready"
    with pytest.raises(GateProtocolError, match="sequence"):
        validate_envelope(envelope(), expected_sequence=1)


def test_hkdf_session_key_is_deterministic_and_nonce_scoped():
    secret = b"s" * 32
    first = derive_session_key(secret, nonce=b"a" * 32)
    assert first == derive_session_key(secret, nonce=b"a" * 32)
    assert first != derive_session_key(secret, nonce=b"b" * 32)
    assert first != derive_session_key(b"t" * 32, nonce=b"a" * 32)
    assert len(first) == 32


@pytest.mark.parametrize("secret,nonce", [
    (b"short", b"a" * 32),
    (b"s" * 32, b"short"),
])
def test_hkdf_rejects_short_secret_or_nonce(secret, nonce):
    with pytest.raises(GateProtocolError):
        derive_session_key(secret, nonce=nonce)


def test_message_mac_verifies_and_rejects_tampering():
    key = derive_session_key(b"s" * 32, nonce=b"a" * 32)
    message = envelope()
    signature = message_mac(key, message)
    assert len(signature) == hashlib.sha256().digest_size
    assert verify_message_mac(key, message, signature)
    assert not verify_message_mac(key, envelope(sequence=1), signature)
    assert not verify_message_mac(key, message, b"short")
    assert not verify_message_mac(key, message, hmac.digest(key, b"wrong", "sha256"))

def test_canonical_json_rejects_unpaired_surrogate():
    with pytest.raises(GateProtocolError, match="Unicode"):
        canonical_json_bytes({"value": "\ud800"})
