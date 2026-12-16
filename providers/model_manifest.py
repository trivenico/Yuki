"""Canonical, bounded model-bundle manifest validation.

This module validates metadata only. It does not verify files, signatures,
licenses, loader identity, or the weights consumed by an inference server.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import unicodedata
from typing import Any, Mapping

_HEX_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}$")
_FORMAT = re.compile(r"^[a-z][a-z0-9_.-]{0,31}$")
_DEFAULT_MAX_FILES = 10_000
_DEFAULT_MAX_FILE_BYTES = 1_099_511_627_776
_DEFAULT_MAX_TOTAL_BYTES = 4_398_046_511_104


class ModelManifestError(ValueError):
    """Raised when a model bundle manifest is invalid or exceeds policy."""


@dataclass(frozen=True, slots=True)
class ModelBundleManifest:
    schema_version: int
    candidate_id: str
    provider_id: str
    model_id: str
    format: str
    files: tuple[tuple[str, int, str], ...]
    total_bytes: int
    manifest_digest: str


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ModelManifestError(f"{field} must be a bounded stable identifier")
    return value


def _safe_relative_path(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ModelManifestError("file path must be non-empty bounded text")
    if unicodedata.normalize("NFC", value) != value:
        raise ModelManifestError("file paths must use NFC Unicode normalization")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ModelManifestError("file path contains a control character")
    if "\\" in value or value.startswith("/") or value.endswith("/"):
        raise ModelManifestError("file path must be a normalized relative POSIX path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ModelManifestError("file path contains an empty or traversal segment")
    if ":" in parts[0]:
        raise ModelManifestError("file path must not contain a drive or URI prefix")
    if any(part.startswith(".") and part in {".", ".."} for part in parts):
        raise ModelManifestError("file path contains a traversal segment")
    return value


def canonical_manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    """Return stable UTF-8 JSON bytes for a validated manifest mapping."""
    if not isinstance(manifest, Mapping):
        raise ModelManifestError("manifest must be a mapping")
    try:
        return json.dumps(
            dict(manifest), ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise ModelManifestError("manifest cannot be represented as canonical JSON") from exc


def validate_model_manifest(
    manifest: Mapping[str, Any],
    *,
    max_files: int = _DEFAULT_MAX_FILES,
    max_file_bytes: int = _DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = _DEFAULT_MAX_TOTAL_BYTES,
) -> ModelBundleManifest:
    """Validate exact schema, portable paths, ordering, sizes and file digests.

    A successful result is a deterministic metadata identity, not proof that
    files exist or that a separate inference process loaded these exact bytes.
    """
    for value, label, minimum in (
        (max_files, "max_files", 1),
        (max_file_bytes, "max_file_bytes", 1),
        (max_total_bytes, "max_total_bytes", 1),
    ):
        if type(value) is not int or value < minimum:
            raise ValueError(f"{label} must be a positive integer")

    if not isinstance(manifest, Mapping):
        raise ModelManifestError("manifest must be a mapping")
    expected = {"schema_version", "candidate_id", "provider_id", "model_id", "format", "files"}
    if set(manifest) != expected:
        raise ModelManifestError("manifest has missing or unsupported fields")
    if type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1:
        raise ModelManifestError("unsupported model manifest schema version")

    candidate_id = _identifier(manifest["candidate_id"], "candidate_id")
    provider_id = _identifier(manifest["provider_id"], "provider_id")
    model_id = _identifier(manifest["model_id"], "model_id")
    bundle_format = manifest["format"]
    if not isinstance(bundle_format, str) or not _FORMAT.fullmatch(bundle_format):
        raise ModelManifestError("format must be a bounded lowercase identifier")

    raw_files = manifest["files"]
    if not isinstance(raw_files, (list, tuple)) or not 1 <= len(raw_files) <= max_files:
        raise ModelManifestError("files must contain between one and max_files entries")

    normalized: list[tuple[str, int, str]] = []
    seen_paths: set[str] = set()
    seen_portable: set[str] = set()
    total = 0
    previous_path = None
    for entry in raw_files:
        if not isinstance(entry, Mapping) or set(entry) != {"path", "size", "sha256"}:
            raise ModelManifestError("each file entry must contain exactly path, size and sha256")
        path = _safe_relative_path(entry["path"])
        size = entry["size"]
        digest = entry["sha256"]
        if type(size) is not int or not 0 <= size <= max_file_bytes:
            raise ModelManifestError("file size must be a bounded non-negative integer")
        if not isinstance(digest, str) or not _HEX_SHA256.fullmatch(digest):
            raise ModelManifestError("file sha256 must be a lowercase SHA-256 digest")
        if path in seen_paths or path.casefold() in seen_portable:
            raise ModelManifestError("manifest contains duplicate or non-portable path collisions")
        if previous_path is not None and path <= previous_path:
            raise ModelManifestError("file entries must be sorted by path")
        seen_paths.add(path)
        seen_portable.add(path.casefold())
        previous_path = path
        total += size
        if total > max_total_bytes:
            raise ModelManifestError("model bundle exceeds the total size limit")
        normalized.append((path, size, digest))

    canonical = {
        "schema_version": 1,
        "candidate_id": candidate_id,
        "provider_id": provider_id,
        "model_id": model_id,
        "format": bundle_format,
        "files": [
            {"path": path, "size": size, "sha256": digest}
            for path, size, digest in normalized
        ],
    }
    digest = hashlib.sha256(canonical_manifest_bytes(canonical)).hexdigest()
    return ModelBundleManifest(
        schema_version=1,
        candidate_id=candidate_id,
        provider_id=provider_id,
        model_id=model_id,
        format=bundle_format,
        files=tuple(normalized),
        total_bytes=total,
        manifest_digest=digest,
    )
