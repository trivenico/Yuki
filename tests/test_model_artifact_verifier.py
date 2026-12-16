from __future__ import annotations

import hashlib
import os

import pytest

from providers.model_artifact_verifier import (
    ModelArtifactVerificationError,
    verify_model_bundle,
)
from providers.model_manifest import ModelBundleManifest, validate_model_manifest


def _write_bundle(root):
    (root / "model").mkdir()
    config = b'{"architecture":"test"}'
    weights = b"yuki-test-weights" * 300
    (root / "model" / "config.json").write_bytes(config)
    (root / "model" / "weights.bin").write_bytes(weights)
    manifest = {
        "schema_version": 1,
        "candidate_id": "candidate-verify",
        "provider_id": "ollama",
        "model_id": "org/test-model",
        "format": "safetensors",
        "files": [
            {"path": "model/config.json", "size": len(config), "sha256": hashlib.sha256(config).hexdigest()},
            {"path": "model/weights.bin", "size": len(weights), "sha256": hashlib.sha256(weights).hexdigest()},
        ],
    }
    return validate_model_manifest(manifest)


def test_verifies_every_file_and_returns_non_attestation_report(tmp_path):
    manifest = _write_bundle(tmp_path)
    report = verify_model_bundle(tmp_path, manifest, chunk_size=4096)
    assert report["files_verified"] == 2
    assert report["total_bytes_verified"] == manifest.total_bytes
    assert report["loaded_model_attested"] is False


def test_rejects_changed_file_bytes(tmp_path):
    manifest = _write_bundle(tmp_path)
    (tmp_path / "model" / "weights.bin").write_bytes(b"tampered")
    with pytest.raises(ModelArtifactVerificationError, match="size|digest"):
        verify_model_bundle(tmp_path, manifest, chunk_size=4096)


def test_rejects_digest_mismatch_with_same_size(tmp_path):
    manifest = _write_bundle(tmp_path)
    path = tmp_path / "model" / "weights.bin"
    original = path.read_bytes()
    path.write_bytes(b"x" * len(original))
    with pytest.raises(ModelArtifactVerificationError, match="digest mismatch"):
        verify_model_bundle(tmp_path, manifest, chunk_size=4096)


def test_rejects_symlinked_file(tmp_path):
    manifest = _write_bundle(tmp_path)
    outside = tmp_path.parent / "outside-model"
    outside.write_bytes(b'{"architecture":"test"}')
    target = tmp_path / "model" / "config.json"
    target.unlink()
    target.symlink_to(outside)
    with pytest.raises(ModelArtifactVerificationError):
        verify_model_bundle(tmp_path, manifest, chunk_size=4096)


def test_rejects_symlinked_directory(tmp_path):
    manifest = _write_bundle(tmp_path)
    real = tmp_path / "model"
    moved = tmp_path / "real-model"
    real.rename(moved)
    real.symlink_to(moved, target_is_directory=True)
    with pytest.raises(ModelArtifactVerificationError):
        verify_model_bundle(tmp_path, manifest, chunk_size=4096)


def test_rejects_symlinked_root(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    manifest = _write_bundle(real)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(ModelArtifactVerificationError):
        verify_model_bundle(link, manifest, chunk_size=4096)


def test_rejects_non_manifest_and_invalid_chunk_size(tmp_path):
    with pytest.raises(TypeError):
        verify_model_bundle(tmp_path, {}, chunk_size=4096)
    manifest = _write_bundle(tmp_path)
    with pytest.raises(ValueError):
        verify_model_bundle(tmp_path, manifest, chunk_size=1)


def test_rejects_hard_linked_artifact(tmp_path):
    manifest = _write_bundle(tmp_path)
    source = tmp_path / "model" / "config.json"
    alias = tmp_path / "model" / "alias.json"
    os.link(source, alias)
    # The manifest file itself now has a link count of two.
    with pytest.raises(ModelArtifactVerificationError, match="hard-linked"):
        verify_model_bundle(tmp_path, manifest, chunk_size=4096)



def test_rejects_forged_noncanonical_manifest_dataclass(tmp_path):
    valid = _write_bundle(tmp_path)
    forged = ModelBundleManifest(
        schema_version=1,
        candidate_id=valid.candidate_id,
        provider_id=valid.provider_id,
        model_id=valid.model_id,
        format=valid.format,
        files=(("../escape.bin", 1, "a" * 64),),
        total_bytes=1,
        manifest_digest="0" * 64,
    )
    with pytest.raises(ModelArtifactVerificationError, match="failed validation"):
        verify_model_bundle(tmp_path, forged, chunk_size=4096)


def test_rejects_manifest_with_forged_derived_digest(tmp_path):
    valid = _write_bundle(tmp_path)
    forged = ModelBundleManifest(
        schema_version=valid.schema_version,
        candidate_id=valid.candidate_id,
        provider_id=valid.provider_id,
        model_id=valid.model_id,
        format=valid.format,
        files=valid.files,
        total_bytes=valid.total_bytes + 1,
        manifest_digest="0" * 64,
    )
    with pytest.raises(ModelArtifactVerificationError, match="not canonical"):
        verify_model_bundle(tmp_path, forged, chunk_size=4096)
