from __future__ import annotations

import base64

import pytest

cryptography = pytest.importorskip("cryptography")
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from providers.model_manifest import canonical_manifest_bytes, validate_model_manifest
from providers.model_manifest_signature import (
    ModelManifestSignatureError,
    verify_model_manifest_signature,
)


def _manifest():
    return {
        "schema_version": 1,
        "candidate_id": "signed-candidate",
        "provider_id": "llama_cpp",
        "model_id": "org/model-v2",
        "format": "gguf",
        "files": [
            {"path": "weights/model.gguf", "size": 4096, "sha256": "a" * 64},
        ],
    }


def _sign(manifest, key_id="release-2026"):
    private_key = Ed25519PrivateKey.generate()
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    validated = validate_model_manifest(manifest)
    canonical = {
        "schema_version": validated.schema_version,
        "candidate_id": validated.candidate_id,
        "provider_id": validated.provider_id,
        "model_id": validated.model_id,
        "format": validated.format,
        "files": [
            {"path": path, "size": size, "sha256": digest}
            for path, size, digest in validated.files
        ],
    }
    signature = private_key.sign(canonical_manifest_bytes(canonical))
    envelope = {
        "schema_version": 1,
        "algorithm": "Ed25519",
        "key_id": key_id,
        "signature": base64.b64encode(signature).decode("ascii"),
    }
    return envelope, {key_id: public_bytes}


def test_verifies_manifest_signature_against_pinned_key():
    manifest = _manifest()
    envelope, keys = _sign(manifest)
    result = verify_model_manifest_signature(
        manifest, envelope, trusted_public_keys=keys
    )
    assert result.manifest.candidate_id == "signed-candidate"
    assert result.key_id == "release-2026"
    assert result.signature_algorithm == "Ed25519"


def test_rejects_manifest_tampering_after_signature():
    manifest = _manifest()
    envelope, keys = _sign(manifest)
    manifest["model_id"] = "attacker/replacement"
    with pytest.raises(ModelManifestSignatureError, match="verification failed"):
        verify_model_manifest_signature(manifest, envelope, trusted_public_keys=keys)


def test_rejects_unknown_or_wrong_pinned_key():
    manifest = _manifest()
    envelope, keys = _sign(manifest)
    with pytest.raises(ModelManifestSignatureError, match="not trusted"):
        verify_model_manifest_signature(manifest, envelope, trusted_public_keys={})
    wrong_key = Ed25519PrivateKey.generate().public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    with pytest.raises(ModelManifestSignatureError, match="verification failed"):
        verify_model_manifest_signature(
            manifest, envelope, trusted_public_keys={envelope["key_id"]: wrong_key}
        )


@pytest.mark.parametrize("envelope", [
    {},
    {"schema_version": True, "algorithm": "Ed25519", "key_id": "k", "signature": "AA=="},
    {"schema_version": 1, "algorithm": "RSA", "key_id": "k", "signature": "AA=="},
    {"schema_version": 1, "algorithm": "Ed25519", "key_id": "../key", "signature": "AA=="},
    {"schema_version": 1, "algorithm": "Ed25519", "key_id": "k", "signature": "%%%"},
])
def test_rejects_invalid_signature_envelopes(envelope):
    with pytest.raises(ModelManifestSignatureError):
        verify_model_manifest_signature(
            _manifest(), envelope, trusted_public_keys={"k": b"x" * 32}
        )


def test_rejects_manifest_with_invalid_schema_before_signature():
    envelope, keys = _sign(_manifest())
    invalid = _manifest()
    invalid["extra"] = "not allowed"
    with pytest.raises(ModelManifestSignatureError, match="manifest failed validation"):
        verify_model_manifest_signature(invalid, envelope, trusted_public_keys=keys)
