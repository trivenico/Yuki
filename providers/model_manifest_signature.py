"""Verify model-manifest signatures against deployment-pinned Ed25519 keys.

This module verifies publisher-key authorization for canonical manifest bytes.
It does not establish license rights, artifact availability, or loaded weights.
"""
from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Any, Mapping

from providers.model_manifest import (
    ModelBundleManifest,
    ModelManifestError,
    canonical_manifest_bytes,
    validate_model_manifest,
)

_KEY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class ModelManifestSignatureError(RuntimeError):
    """Raised when a manifest signature cannot be trusted or verified."""


@dataclass(frozen=True, slots=True)
class VerifiedManifestSignature:
    manifest: ModelBundleManifest
    key_id: str
    signature_algorithm: str = "Ed25519"


def _canonical_manifest_mapping(manifest: ModelBundleManifest) -> dict[str, Any]:
    return {
        "schema_version": manifest.schema_version,
        "candidate_id": manifest.candidate_id,
        "provider_id": manifest.provider_id,
        "model_id": manifest.model_id,
        "format": manifest.format,
        "files": [
            {"path": path, "size": size, "sha256": digest}
            for path, size, digest in manifest.files
        ],
    }


def verify_model_manifest_signature(
    manifest_data: Mapping[str, Any],
    signature_envelope: Mapping[str, Any],
    *,
    trusted_public_keys: Mapping[str, bytes],
) -> VerifiedManifestSignature:
    """Verify an exact signature envelope using only deployment-pinned keys.

    Expected envelope fields are exactly schema_version, algorithm, key_id and
    signature. The signature is strict base64 over canonical validated JSON.
    No key discovery, network access, trust-on-first-use, or fallback occurs.
    """
    try:
        manifest = validate_model_manifest(manifest_data)
    except (TypeError, ValueError) as exc:
        raise ModelManifestSignatureError("model manifest failed validation") from exc

    if not isinstance(signature_envelope, Mapping) or set(signature_envelope) != {
        "schema_version", "algorithm", "key_id", "signature"
    }:
        raise ModelManifestSignatureError("signature envelope has an unsupported schema")
    if type(signature_envelope["schema_version"]) is not int or signature_envelope["schema_version"] != 1:
        raise ModelManifestSignatureError("unsupported signature envelope version")
    if signature_envelope["algorithm"] != "Ed25519":
        raise ModelManifestSignatureError("unsupported manifest signature algorithm")
    key_id = signature_envelope["key_id"]
    if not isinstance(key_id, str) or not _KEY_ID.fullmatch(key_id):
        raise ModelManifestSignatureError("invalid manifest signing key identifier")
    if not isinstance(trusted_public_keys, Mapping):
        raise TypeError("trusted_public_keys must be a deployment-pinned mapping")
    public_key_bytes = trusted_public_keys.get(key_id)
    if not isinstance(public_key_bytes, bytes) or len(public_key_bytes) != 32:
        raise ModelManifestSignatureError("manifest signing key is not trusted")

    encoded = signature_envelope["signature"]
    if not isinstance(encoded, str) or len(encoded) > 256:
        raise ModelManifestSignatureError("invalid manifest signature encoding")
    try:
        signature = base64.b64decode(encoded.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise ModelManifestSignatureError("invalid manifest signature encoding") from exc
    if len(signature) != 64:
        raise ModelManifestSignatureError("invalid Ed25519 signature length")

    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise ModelManifestSignatureError(
            "Ed25519 verification requires the optional cryptography dependency"
        ) from exc

    payload = canonical_manifest_bytes(_canonical_manifest_mapping(manifest))
    try:
        Ed25519PublicKey.from_public_bytes(public_key_bytes).verify(signature, payload)
    except (InvalidSignature, ValueError) as exc:
        raise ModelManifestSignatureError("model manifest signature verification failed") from exc

    return VerifiedManifestSignature(manifest=manifest, key_id=key_id)
