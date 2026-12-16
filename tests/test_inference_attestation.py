from __future__ import annotations

import base64

import pytest

pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from providers.inference_attestation import (
    InferenceAttestationError,
    verify_inference_attestation,
)
from providers.model_manifest import canonical_manifest_bytes


def _signed_attestation():
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    envelope = {
        "schema_version": 1,
        "algorithm": "Ed25519",
        "key_id": "supervisor-2026",
        "server_id": "local-inference-a",
        "process_generation": "boot-0007",
        "candidate_id": "candidate-17",
        "provider_id": "llama_cpp",
        "model_id": "org/model-v2",
        "manifest_digest": "a" * 64,
        "loaded_artifact_digest": "b" * 64,
        "loader_version": "llama.cpp-1.2.3",
        "nonce": "challenge-unique-001",
        "issued_at": 1000,
        "expires_at": 1045,
    }
    envelope["signature"] = base64.b64encode(
        private_key.sign(canonical_manifest_bytes(envelope))
    ).decode("ascii")
    return envelope, {"supervisor-2026": public_key}, private_key


def _verify(envelope, keys, **overrides):
    expected = {
        "trusted_public_keys": keys,
        "expected_nonce": "challenge-unique-001",
        "expected_server_id": "local-inference-a",
        "expected_process_generation": "boot-0007",
        "expected_candidate_id": "candidate-17",
        "expected_provider_id": "llama_cpp",
        "expected_model_id": "org/model-v2",
        "expected_manifest_digest": "a" * 64,
        "expected_artifact_digest": "b" * 64,
        "now": 1020,
    }
    expected.update(overrides)
    return verify_inference_attestation(envelope, **expected)


def test_verifies_signed_challenge_bound_loaded_artifact_claim():
    envelope, keys, _private_key = _signed_attestation()
    result = _verify(envelope, keys)
    assert result.server_id == "local-inference-a"
    assert result.process_generation == "boot-0007"
    assert result.loaded_artifact_digest == "b" * 64
    assert result.expires_at == 1045


@pytest.mark.parametrize("field,value", [
    ("nonce", "replayed-challenge"),
    ("server_id", "other-server"),
    ("process_generation", "old-process"),
    ("candidate_id", "other-candidate"),
    ("provider_id", "other-provider"),
    ("model_id", "other-model"),
    ("manifest_digest", "c" * 64),
    ("loaded_artifact_digest", "d" * 64),
])
def test_rejects_identity_or_challenge_mismatch(field, value):
    envelope, keys, _private_key = _signed_attestation()
    mismatch = {
        "nonce": {"expected_nonce": value},
        "server_id": {"expected_server_id": value},
        "process_generation": {"expected_process_generation": value},
        "candidate_id": {"expected_candidate_id": value},
        "provider_id": {"expected_provider_id": value},
        "model_id": {"expected_model_id": value},
        "manifest_digest": {"expected_manifest_digest": value},
        "loaded_artifact_digest": {"expected_artifact_digest": value},
    }[field]
    with pytest.raises(InferenceAttestationError, match="does not match"):
        _verify(envelope, keys, **mismatch)


def test_rejects_modified_signed_payload():
    envelope, keys, private_key = _signed_attestation()
    envelope["loader_version"] = "untrusted-loader"
    with pytest.raises(InferenceAttestationError, match="signature verification failed"):
        _verify(envelope, keys)


def test_rejects_unknown_key_and_invalid_signature():
    envelope, keys, private_key = _signed_attestation()
    with pytest.raises(InferenceAttestationError, match="not trusted"):
        _verify(envelope, {})
    envelope["signature"] = base64.b64encode(b"x" * 64).decode("ascii")
    with pytest.raises(InferenceAttestationError, match="signature verification failed"):
        _verify(envelope, keys)


@pytest.mark.parametrize(("issued_at", "expires_at", "now"), [
    (900, 1000, 1020),
    (1000, 1400, 1020),
    (1030, 1045, 1020),
    (1000, 1010, 1020),
])
def test_rejects_expired_future_or_overlong_attestation(issued_at, expires_at, now):
    envelope, keys, private_key = _signed_attestation()
    envelope["issued_at"] = issued_at
    envelope["expires_at"] = expires_at
    envelope["signature"] = base64.b64encode(
        private_key.sign(canonical_manifest_bytes({
            key: value for key, value in envelope.items() if key != "signature"
        }))
    ).decode("ascii")
    with pytest.raises(InferenceAttestationError):
        _verify(envelope, keys, now=now)


def test_rejects_unknown_fields_and_boolean_timestamps():
    envelope, keys, private_key = _signed_attestation()
    envelope["debug"] = "unexpected"
    with pytest.raises(InferenceAttestationError, match="unsupported schema"):
        _verify(envelope, keys)
    envelope.pop("debug")
    envelope["issued_at"] = True
    with pytest.raises(InferenceAttestationError, match="integer epoch"):
        _verify(envelope, keys)


def test_rejects_wrong_expected_artifact_digest():
    envelope, keys, private_key = _signed_attestation()
    with pytest.raises(InferenceAttestationError, match="loaded_artifact_digest"):
        _verify(envelope, keys, expected_artifact_digest="e" * 64)
