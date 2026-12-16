from __future__ import annotations

import copy
import hashlib

import pytest

from providers.model_manifest import (
    ModelManifestError,
    canonical_manifest_bytes,
    validate_model_manifest,
)


def _manifest():
    return {
        "schema_version": 1,
        "candidate_id": "candidate-001",
        "provider_id": "llama_cpp",
        "model_id": "org/model-v1",
        "format": "gguf",
        "files": [
            {"path": "model/config.json", "size": 12, "sha256": "a" * 64},
            {"path": "model/weights.gguf", "size": 4096, "sha256": "b" * 64},
        ],
    }


def test_manifest_validation_returns_stable_identity():
    first = validate_model_manifest(_manifest())
    second = validate_model_manifest(copy.deepcopy(_manifest()))
    assert first == second
    assert first.total_bytes == 4108
    assert len(first.manifest_digest) == 64


def test_canonical_json_uses_stable_key_order_and_compact_encoding():
    assert canonical_manifest_bytes({"z": 1, "a": "é"}) == (
        '{"a":"é","z":1}'.encode("utf-8")
    )


@pytest.mark.parametrize("path", [
    "../weights.gguf",
    "model/../weights.gguf",
    "/absolute/weights.gguf",
    "C:/models/weights.gguf",
    "model\\weights.gguf",
    "model//weights.gguf",
    "./weights.gguf",
    "model/",
    "model/./weights.gguf",
])
def test_manifest_rejects_unsafe_or_nonportable_paths(path):
    manifest = _manifest()
    manifest["files"] = [{"path": path, "size": 1, "sha256": "a" * 64}]
    with pytest.raises(ModelManifestError):
        validate_model_manifest(manifest)


def test_manifest_rejects_case_insensitive_path_collision():
    manifest = _manifest()
    manifest["files"] = [
        {"path": "Model/weights.gguf", "size": 1, "sha256": "a" * 64},
        {"path": "model/weights.gguf", "size": 1, "sha256": "b" * 64},
    ]
    with pytest.raises(ModelManifestError, match="collisions"):
        validate_model_manifest(manifest)


def test_manifest_requires_sorted_unique_file_entries():
    manifest = _manifest()
    manifest["files"].reverse()
    with pytest.raises(ModelManifestError, match="sorted"):
        validate_model_manifest(manifest)


@pytest.mark.parametrize("size", [True, -1, 1.5, "12"])
def test_manifest_rejects_invalid_file_sizes(size):
    manifest = _manifest()
    manifest["files"] = [{"path": "weights.gguf", "size": size, "sha256": "a" * 64}]
    with pytest.raises(ModelManifestError):
        validate_model_manifest(manifest)


def test_manifest_rejects_invalid_digest_and_extra_keys():
    manifest = _manifest()
    manifest["files"][0]["sha256"] = "A" * 64
    with pytest.raises(ModelManifestError):
        validate_model_manifest(manifest)
    manifest = _manifest()
    manifest["unexpected"] = "value"
    with pytest.raises(ModelManifestError):
        validate_model_manifest(manifest)


def test_manifest_enforces_file_count_per_file_and_total_limits():
    with pytest.raises(ModelManifestError, match="max_files"):
        validate_model_manifest(_manifest(), max_files=1)
    with pytest.raises(ModelManifestError, match="file size"):
        validate_model_manifest(_manifest(), max_file_bytes=100)
    with pytest.raises(ModelManifestError, match="total size"):
        validate_model_manifest(_manifest(), max_total_bytes=100)


def test_manifest_rejects_boolean_schema_version():
    manifest = _manifest()
    manifest["schema_version"] = True
    with pytest.raises(ModelManifestError):
        validate_model_manifest(manifest)


def test_manifest_digest_changes_when_file_content_digest_changes():
    original = validate_model_manifest(_manifest())
    changed = _manifest()
    changed["files"][0]["sha256"] = hashlib.sha256(b"different").hexdigest()
    assert validate_model_manifest(changed).manifest_digest != original.manifest_digest


def test_manifest_is_metadata_only_and_does_not_claim_file_verification():
    result = validate_model_manifest(_manifest())
    assert result.candidate_id == "candidate-001"
    assert not hasattr(result, "verified")
    assert not hasattr(result, "signature")
