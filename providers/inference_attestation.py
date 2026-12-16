"""Verify signed, challenge-bound claims from a trusted inference supervisor.

This verifies an attestation response; it does not launch, supervise, inspect,
or control an inference server. The caller must issue and consume a unique
single-use nonce and bind the response to the live server process generation.
"""
from __future__ import annotations

import base64
import binascii
import re
import time
from dataclasses import dataclass
from typing import Any, Mapping

from providers.model_manifest import canonical_manifest_bytes

_HEX_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./:-]{0,127}$")
_ATTESTATION_FIELDS = {
    "schema_version",
    "algorithm",
    "key_id",
    "server_id",
    "process_generation",
    "candidate_id",
    "provider_id",
    "model_id",
    "manifest_digest",
    "loaded_artifact_digest",
    "loader_version",
    "nonce",
    "issued_at",
    "expires_at",
    "signature",
}


class InferenceAttestationError(RuntimeError):
    """Raised when a loaded-model attestation is missing or untrustworthy."""


@dataclass(frozen=True, slots=True)
class VerifiedInferenceAttestation:
    server_id: str
    process_generation: str
    candidate_id: str
    provider_id: str
    model_id: str
    manifest_digest: str
    loaded_artifact_digest: str
    loader_version: str
    key_id: str
    issued_at: int
    expires_at: int


def _token(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise InferenceAttestationError(f"invalid attestation {field}")
    return value


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _HEX_SHA256.fullmatch(value):
        raise InferenceAttestationError(f"invalid attestation {field}")
    return value


def _signed_payload(envelope: Mapping[str, Any]) -> bytes:
    return canonical_manifest_bytes({
        key: value for key, value in envelope.items() if key != "signature"
    })


def verify_inference_attestation(
    envelope: Mapping[str, Any],
    *,
    trusted_public_keys: Mapping[str, bytes],
    expected_nonce: str,
    expected_server_id: str,
    expected_process_generation: str,
    expected_candidate_id: str,
    expected_provider_id: str,
    expected_model_id: str,
    expected_manifest_digest: str,
    expected_artifact_digest: str,
    now: int | None = None,
    max_ttl_seconds: int = 60,
    clock_skew_seconds: int = 5,
) -> VerifiedInferenceAttestation:
    """Verify a supervisor-signed response to a fresh challenge.

    Nonce uniqueness/one-time consumption and process-generation observation
    are caller responsibilities. The verifier compares all supplied expected
    identities and rejects expired, future-dated, or overlong attestations.
    """
    if not isinstance(envelope, Mapping) or set(envelope) != _ATTESTATION_FIELDS:
        raise InferenceAttestationError("attestation has an unsupported schema")
    if type(envelope["schema_version"]) is not int or envelope["schema_version"] != 1:
        raise InferenceAttestationError("unsupported attestation version")
    if envelope["algorithm"] != "Ed25519":
        raise InferenceAttestationError("unsupported attestation algorithm")

    key_id = _token(envelope["key_id"], "key_id")
    public_key = trusted_public_keys.get(key_id) if isinstance(trusted_public_keys, Mapping) else None
    if not isinstance(public_key, bytes) or len(public_key) != 32:
        raise InferenceAttestationError("attestation signing key is not trusted")

    fields = {
        "server_id": _token(envelope["server_id"], "server_id"),
        "process_generation": _token(envelope["process_generation"], "process_generation"),
        "candidate_id": _token(envelope["candidate_id"], "candidate_id"),
        "provider_id": _token(envelope["provider_id"], "provider_id"),
        "model_id": _token(envelope["model_id"], "model_id"),
        "manifest_digest": _digest(envelope["manifest_digest"], "manifest_digest"),
        "loaded_artifact_digest": _digest(envelope["loaded_artifact_digest"], "loaded_artifact_digest"),
        "loader_version": _token(envelope["loader_version"], "loader_version"),
        "nonce": _token(envelope["nonce"], "nonce"),
    }
    expected = {
        "server_id": expected_server_id,
        "process_generation": expected_process_generation,
        "candidate_id": expected_candidate_id,
        "provider_id": expected_provider_id,
        "model_id": expected_model_id,
        "manifest_digest": expected_manifest_digest,
        "loaded_artifact_digest": expected_artifact_digest,
        "nonce": expected_nonce,
    }
    for name, expected_value in expected.items():
        if fields[name] != expected_value:
            raise InferenceAttestationError(f"attestation {name} does not match the active challenge")

    issued_at, expires_at = envelope["issued_at"], envelope["expires_at"]
    if type(issued_at) is not int or type(expires_at) is not int:
        raise InferenceAttestationError("attestation timestamps must be integer epoch seconds")
    if type(max_ttl_seconds) is not int or not 1 <= max_ttl_seconds <= 300:
        raise ValueError("max_ttl_seconds must be between 1 and 300")
    if type(clock_skew_seconds) is not int or not 0 <= clock_skew_seconds <= 30:
        raise ValueError("clock_skew_seconds must be between 0 and 30")
    current = int(time.time()) if now is None else now
    if type(current) is not int:
        raise ValueError("now must be integer epoch seconds")
    if expires_at <= issued_at or expires_at - issued_at > max_ttl_seconds:
        raise InferenceAttestationError("attestation validity window is invalid")
    if issued_at > current + clock_skew_seconds or expires_at < current:
        raise InferenceAttestationError("attestation is not currently valid")

    encoded = envelope["signature"]
    if not isinstance(encoded, str) or len(encoded) > 256:
        raise InferenceAttestationError("invalid attestation signature encoding")
    try:
        signature = base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise InferenceAttestationError("invalid attestation signature encoding") from exc
    if len(signature) != 64:
        raise InferenceAttestationError("invalid Ed25519 signature length")

    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise InferenceAttestationError(
            "Ed25519 attestation verification requires the cryptography dependency"
        ) from exc
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, _signed_payload(envelope))
    except (InvalidSignature, ValueError) as exc:
        raise InferenceAttestationError("attestation signature verification failed") from exc

    return VerifiedInferenceAttestation(
        server_id=fields["server_id"],
        process_generation=fields["process_generation"],
        candidate_id=fields["candidate_id"],
        provider_id=fields["provider_id"],
        model_id=fields["model_id"],
        manifest_digest=fields["manifest_digest"],
        loaded_artifact_digest=fields["loaded_artifact_digest"],
        loader_version=fields["loader_version"],
        key_id=key_id,
        issued_at=issued_at,
        expires_at=expires_at,
    )
