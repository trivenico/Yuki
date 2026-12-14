"""Integrity-checked local model artifact registry.

The registry verifies metadata and bytes only. It never downloads, imports,
unpickles, executes or activates model artifacts.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import urlparse

from core.portable_paths import ensure_private_directory
from core.secure_local_files import read_bounded_regular_file

_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.-]+)?$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_ALLOWED_ORIGINS = frozenset({
    "random_init", "yuki_checkpoint", "third_party_checkpoint", "yuki_finetune",
})
_ALLOWED_FAMILIES = frozenset({
    "language", "embedding", "reranker", "vision", "speech", "classifier",
})
_REQUIRED_ARTIFACTS = frozenset({"weights", "tokenizer", "config"})
_REQUIRED_FIELDS = frozenset({
    "schema_version", "model_id", "version", "family", "architecture",
    "origin", "license", "training_data", "tasks", "artifacts",
})
_MAX_MANIFEST_BYTES = 64 * 1024
_MAX_METADATA_BYTES = 4 * 1024 * 1024
_MAX_WEIGHTS_BYTES = 512 * 1024 * 1024


class ModelRegistryError(ValueError):
    """A model manifest or artifact did not satisfy the integrity contract."""


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ModelRegistryError("model manifest contains duplicate keys")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ModelRegistryError("model manifest contains a non-finite number")


def _safe_relative_path(root: Path, relative: Any, label: str) -> Path:
    if not isinstance(relative, str) or not relative or len(relative) > 512:
        raise ModelRegistryError(f"{label} path must be bounded relative text")
    if "\x00" in relative or "\\" in relative:
        raise ModelRegistryError(f"{label} path contains an unsupported separator")
    posix = PurePosixPath(relative)
    windows = PureWindowsPath(relative)
    if posix.is_absolute() or windows.is_absolute() or windows.drive:
        raise ModelRegistryError(f"{label} path must be relative")
    if any(part in {"", ".", ".."} for part in posix.parts):
        raise ModelRegistryError(f"{label} path contains traversal")
    candidate = root
    for index, part in enumerate(posix.parts):
        candidate = candidate / part
        try:
            info = candidate.lstat()
        except OSError as exc:
            raise ModelRegistryError(f"{label} path is missing or unreadable") from exc
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ModelRegistryError(f"{label} path contains a link or reparse point")
        if index < len(posix.parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise ModelRegistryError(f"{label} parent component is not a directory")
    return candidate


def _read_manifest(path: Path) -> dict:
    try:
        payload = read_bounded_regular_file(path, max_bytes=_MAX_MANIFEST_BYTES)
        value = json.loads(
            payload.decode("utf-8", errors="strict"),
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except ModelRegistryError:
        raise
    except Exception as exc:
        raise ModelRegistryError("model manifest is not safe UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise ModelRegistryError("model manifest must be an object")
    return value


def _validate_lineage(origin: str, lineage: Any) -> dict | None:
    if origin in {"third_party_checkpoint", "yuki_finetune"}:
        required = {
            "source_repo", "revision", "upstream_license", "source_url", "modifications",
        }
        if not isinstance(lineage, dict) or set(lineage) != required:
            raise ModelRegistryError("third-party and fine-tuned models require complete lineage metadata")
        for field in ("source_repo", "revision", "upstream_license", "source_url"):
            value = lineage[field]
            if not isinstance(value, str) or not value.strip() or len(value) > 1000:
                raise ModelRegistryError(f"lineage {field} is invalid")
        parsed = urlparse(lineage["source_url"])
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
            raise ModelRegistryError("lineage source_url must be an HTTPS URL")
        if not isinstance(lineage["modifications"], list) or len(lineage["modifications"]) > 64:
            raise ModelRegistryError("lineage modifications must be a bounded list")
        if any(not isinstance(item, str) or not item.strip() or len(item) > 500
               for item in lineage["modifications"]):
            raise ModelRegistryError("lineage modification entries are invalid")
        return dict(lineage)
    if lineage is not None:
        raise ModelRegistryError("first-party random-init/checkpoint origins cannot declare third-party lineage")
    return None


class ModelRegistry:
    """Verify immutable local model manifests and artifact digests."""

    def __init__(self, root: str | Path):
        if not isinstance(root, (str, Path)) or not str(root).strip():
            raise ModelRegistryError("model registry root is required")
        try:
            self.root = ensure_private_directory(Path(root).expanduser().absolute())
        except OSError as exc:
            raise ModelRegistryError("model registry root is unsafe") from exc

    def load(self, manifest_path: str | Path) -> dict:
        relative = str(manifest_path)
        manifest_file = _safe_relative_path(self.root, relative, "manifest")
        if not stat.S_ISREG(manifest_file.lstat().st_mode):
            raise ModelRegistryError("manifest must be a regular file")
        data = _read_manifest(manifest_file)
        if not _REQUIRED_FIELDS.issubset(data) or set(data) - _REQUIRED_FIELDS - {"lineage"}:
            raise ModelRegistryError("model manifest has missing or unsupported fields")
        if type(data["schema_version"]) is not int or data["schema_version"] != 1:
            raise ModelRegistryError("unsupported model manifest schema version")
        if not isinstance(data["model_id"], str) or not _ID.fullmatch(data["model_id"]):
            raise ModelRegistryError("model_id is invalid")
        if not isinstance(data["version"], str) or not _VERSION.fullmatch(data["version"]):
            raise ModelRegistryError("version must use semantic versioning")
        if not isinstance(data["family"], str) or data["family"] not in _ALLOWED_FAMILIES:
            raise ModelRegistryError("unsupported model family")
        if not isinstance(data["architecture"], str) or not data["architecture"].strip() or len(data["architecture"]) > 120:
            raise ModelRegistryError("architecture must be a bounded identifier")
        if not isinstance(data["origin"], str) or data["origin"] not in _ALLOWED_ORIGINS:
            raise ModelRegistryError("unsupported model origin")
        for field in ("license", "training_data"):
            if not isinstance(data[field], str) or not data[field].strip() or len(data[field]) > 4000:
                raise ModelRegistryError(f"{field} must document provenance")
        lineage = _validate_lineage(data["origin"], data.get("lineage"))
        tasks = data["tasks"]
        if (not isinstance(tasks, list) or not tasks or len(tasks) > 32
                or any(not isinstance(item, str) or not item.strip() or len(item) > 80 for item in tasks)
                or len(set(tasks)) != len(tasks)):
            raise ModelRegistryError("tasks must be a non-empty list of unique bounded names")
        artifacts = data["artifacts"]
        if not isinstance(artifacts, dict) or set(artifacts) != _REQUIRED_ARTIFACTS:
            raise ModelRegistryError("artifacts must define weights, tokenizer and config")

        verified = {}
        for name, descriptor in artifacts.items():
            if not isinstance(descriptor, dict) or set(descriptor) != {"path", "sha256"}:
                raise ModelRegistryError(f"{name} artifact descriptor is invalid")
            expected = descriptor["sha256"]
            if not isinstance(expected, str) or not _SHA256.fullmatch(expected):
                raise ModelRegistryError(f"{name} SHA-256 digest is invalid")
            path = _safe_relative_path(self.root, descriptor["path"], name)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ModelRegistryError(f"{name} must be a regular single-link file")
            limit = _MAX_WEIGHTS_BYTES if name == "weights" else _MAX_METADATA_BYTES
            try:
                payload = read_bounded_regular_file(path, max_bytes=limit)
            except Exception as exc:
                raise ModelRegistryError(f"{name} artifact cannot be read safely") from exc
            actual = hashlib.sha256(payload).hexdigest()
            if actual != expected:
                raise ModelRegistryError(f"{name} artifact integrity check failed")
            verified[name] = {
                "path": str(path), "sha256": actual, "size_bytes": len(payload),
            }

        return {
            **data,
            **({"lineage": lineage} if lineage is not None else {}),
            "manifest_path": str(manifest_file),
            "artifacts": verified,
            "verified": True,
        }
