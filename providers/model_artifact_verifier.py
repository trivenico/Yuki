"""Verify every file in a validated model bundle manifest.

The POSIX implementation walks from an opened trusted root using directory
file descriptors and O_NOFOLLOW, avoiding path re-resolution between checks
and opens. The portable fallback performs conservative path checks but cannot
provide the same race resistance; deployments should use immutable artifact
storage and a platform-specific hardened verifier.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import stat
from pathlib import Path
from typing import Any

from providers.model_manifest import ModelBundleManifest, validate_model_manifest


class ModelArtifactVerificationError(RuntimeError):
    """Raised when a model bundle does not match its validated manifest."""


def _open_posix_file(root_fd: int, parts: tuple[str, ...]) -> int:
    directory_fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            next_fd = os.open(
                part,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory_fd,
            )
            os.close(directory_fd)
            directory_fd = next_fd
        return os.open(
            parts[-1],
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=directory_fd,
        )
    finally:
        os.close(directory_fd)


def _hash_open_file(fd: int, *, expected_size: int, chunk_size: int) -> tuple[str, int]:
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode):
        raise ModelArtifactVerificationError("manifest entry is not a regular file")
    if before.st_nlink != 1:
        raise ModelArtifactVerificationError("hard-linked model artifacts are not accepted")
    if before.st_size != expected_size:
        raise ModelArtifactVerificationError("model artifact size does not match manifest")
    digest = hashlib.sha256()
    total = 0
    while True:
        chunk = os.read(fd, chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > expected_size:
            raise ModelArtifactVerificationError("model artifact grew while being verified")
        digest.update(chunk)
    after = os.fstat(fd)
    if (
        before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or total != expected_size
    ):
        raise ModelArtifactVerificationError("model artifact changed during verification")
    return digest.hexdigest(), total


def verify_model_bundle(
    root: str | os.PathLike[str],
    manifest: ModelBundleManifest,
    *,
    chunk_size: int = 1024 * 1024,
) -> dict[str, Any]:
    """Hash all manifest files beneath root and return an immutable identity report.

    The manifest must first be produced by validate_model_manifest. This
    function never loads a model or starts an inference process.
    """
    if not isinstance(manifest, ModelBundleManifest):
        raise TypeError("manifest must be a validated ModelBundleManifest")
    if type(chunk_size) is not int or not 4096 <= chunk_size <= 16 * 1024 * 1024:
        raise ValueError("chunk_size must be between 4096 and 16777216 bytes")

    # Dataclasses can be instantiated directly; revalidate their contents rather
    # than trusting that callers used validate_model_manifest().
    try:
        canonical = validate_model_manifest({
            "schema_version": manifest.schema_version,
            "candidate_id": manifest.candidate_id,
            "provider_id": manifest.provider_id,
            "model_id": manifest.model_id,
            "format": manifest.format,
            "files": [
                {"path": path, "size": size, "sha256": digest}
                for path, size, digest in manifest.files
            ],
        })
    except (TypeError, ValueError, AttributeError) as exc:
        raise ModelArtifactVerificationError("manifest object failed validation") from exc
    if canonical != manifest:
        raise ModelArtifactVerificationError("manifest object is not canonical")

    root_path = Path(root).expanduser()
    try:
        root_stat = root_path.lstat()
    except OSError as exc:
        raise ModelArtifactVerificationError("artifact root is unavailable") from exc
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        raise ModelArtifactVerificationError("artifact root must be a real directory")

    files_verified = []
    total_verified = 0
    use_dir_fd = (
        os.name == "posix"
        and os.open in getattr(os, "supports_dir_fd", set())
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
    )
    root_fd = None
    try:
        if use_dir_fd:
            root_fd = os.open(
                root_path,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            )
            opened_root = os.fstat(root_fd)
            if (opened_root.st_dev, opened_root.st_ino) != (root_stat.st_dev, root_stat.st_ino):
                raise ModelArtifactVerificationError("artifact root changed during verification")

        for relative_path, expected_size, expected_digest in manifest.files:
            parts = tuple(relative_path.split("/"))
            if use_dir_fd:
                fd = _open_posix_file(root_fd, parts)
            else:
                candidate = root_path
                for part in parts:
                    candidate = candidate / part
                    try:
                        component_stat = candidate.lstat()
                    except OSError as exc:
                        raise ModelArtifactVerificationError("manifest artifact is missing") from exc
                    if stat.S_ISLNK(component_stat.st_mode):
                        raise ModelArtifactVerificationError("symlink model artifacts are not accepted")
                if not candidate.is_file():
                    raise ModelArtifactVerificationError("manifest entry is not a regular file")
                fd = os.open(candidate, os.O_RDONLY)
            try:
                actual_digest, actual_size = _hash_open_file(
                    fd, expected_size=expected_size, chunk_size=chunk_size
                )
            except OSError as exc:
                raise ModelArtifactVerificationError("could not read model artifact safely") from exc
            finally:
                os.close(fd)
            if not hmac.compare_digest(actual_digest, expected_digest):
                raise ModelArtifactVerificationError(
                    f"model artifact digest mismatch: {relative_path}"
                )
            total_verified += actual_size
            files_verified.append(relative_path)
    except OSError as exc:
        raise ModelArtifactVerificationError("model bundle contains an unsafe or unreadable path") from exc
    finally:
        if root_fd is not None:
            os.close(root_fd)

    return {
        "candidate_id": manifest.candidate_id,
        "provider_id": manifest.provider_id,
        "model_id": manifest.model_id,
        "manifest_digest": manifest.manifest_digest,
        "files_verified": len(files_verified),
        "total_bytes_verified": total_verified,
        "verified_paths": tuple(files_verified),
        "verification_scope": "artifact_files_at_verification_time",
        "loaded_model_attested": False,
    }
