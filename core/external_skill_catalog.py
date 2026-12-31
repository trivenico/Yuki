"""Metadata-only, quarantined catalogue for imported third-party skill guidance.

This module never imports or executes skill code. Imported content remains
quarantined until a human reviewer records security and license review, then
explicitly enables it. Runtime loading is intentionally a separate later step.
"""
from __future__ import annotations

import hashlib
from contextlib import contextmanager
import json
import os
import re
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from core.portable_paths import data_root
from core.skill_packs import read_skill_pack_bytes

_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,95}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40,64}$")
_PATH_RE = re.compile(r"^[A-Za-z0-9_.@/-]{1,240}$")
_ALLOWED_STATES = {"quarantined", "reviewed", "enabled", "disabled", "revoked", "removed"}
_LOCK = RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_catalog_json_key")
        result[key] = value
    return result


def _read_json(path: Path) -> dict[str, Any]:
    descriptor = None
    try:
        # O_NOFOLLOW is not available on every supported Windows runtime.
        # Inspect the directory entry first, reject reparse points, then bind
        # the opened descriptor to the same file identity to close the swap race.
        path_info = os.lstat(path)
        reparse_point = bool(
            getattr(path_info, "st_file_attributes", 0) & 0x400
        )
        if stat.S_ISLNK(path_info.st_mode) or reparse_point:
            raise ValueError("catalog_record_not_private_regular_file")
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or (info.st_dev, info.st_ino) != (path_info.st_dev, path_info.st_ino)
        ):
            raise ValueError("catalog_record_not_private_regular_file")
        if info.st_size > 96 * 1024:
            raise ValueError("catalog_record_unsafe_or_oversized")
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            descriptor = None
            raw = handle.read(96 * 1024 + 1)
        if len(raw) > 96 * 1024:
            raise ValueError("catalog_record_unsafe_or_oversized")
        value = json.loads(raw, object_pairs_hook=_unique_pairs)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise ValueError("catalog_record_invalid") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if not isinstance(value, dict):
        raise ValueError("catalog_record_must_be_object")
    return value


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".skill-catalog-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        # Per-record writes are serialized in-process and atomically published.
        os.replace(temporary, path)
        if os.name == "posix":
            directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
            directory_fd = os.open(path.parent, directory_flags)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


class ExternalSkillCatalog:
    """Local metadata registry; it does not grant runtime execution capability."""

    def __init__(self, directory: str | Path | None = None, *, owner_id: str):
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 512:
            raise ValueError("authenticated_or_local_owner_identity_required")
        requested_directory = (
            Path(directory).expanduser() if directory else data_root() / "external_skill_catalog"
        )
        if requested_directory.is_symlink():
            raise ValueError("external_skill_catalog_directory_unsafe")
        base_directory = requested_directory.resolve()
        base_directory.mkdir(parents=True, exist_ok=True)
        if base_directory.is_symlink() or not base_directory.is_dir():
            raise ValueError("external_skill_catalog_directory_unsafe")
        if os.name == "posix":
            base_directory.chmod(0o700)
        owner_digest = hashlib.sha256(
            b"YUKI_EXTERNAL_SKILL_CATALOG_OWNER_V1:" + owner_id.encode("utf-8")
        ).hexdigest()
        self.directory = base_directory / owner_digest
        if self.directory.is_symlink():
            raise ValueError("external_skill_catalog_directory_unsafe")
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory.is_symlink() or not self.directory.is_dir():
            raise ValueError("external_skill_catalog_directory_unsafe")
        if os.name == "posix":
            self.directory.chmod(0o700)

    @contextmanager
    def _transaction_lock(self):
        """Serialize catalog read-modify-write transactions across processes."""
        lock_path = self.directory / ".catalog.lock"
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(lock_path, flags, 0o600)
        locked = False
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("catalog_lock_file_unsafe")
            if os.name == "posix":
                os.fchmod(descriptor, 0o600)
                import fcntl
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                locked = True
            else:
                import msvcrt
                if info.st_size == 0:
                    os.write(descriptor, b"0")
                    os.fsync(descriptor)
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_LOCK, 1)
                locked = True
            with _LOCK:
                yield
        finally:
            try:
                if locked and os.name == "posix":
                    import fcntl
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                elif locked:
                    import msvcrt
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            finally:
                os.close(descriptor)

    def _path(self, skill_id: str) -> Path:
        if not isinstance(skill_id, str) or not _ID_RE.fullmatch(skill_id):
            raise ValueError("invalid_external_skill_id")
        filename = hashlib.sha256(skill_id.encode("utf-8")).hexdigest() + ".json"
        # Keep the final path unresolved so _read_json can detect a symlink
        # rather than silently following it to another catalog record.
        path = self.directory / filename
        if path.parent != self.directory:
            raise ValueError("invalid_catalog_path")
        return path

    def _stage(
        self,
        source_file: str | Path,
        *,
        skill_id: str,
        repository: str,
        source_path: str,
        commit: str,
        license_id: str,
        actor: str,
        replace_existing: bool,
        require_existing: bool,
        dependency_manifest_inventory: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Parse metadata/content and place it in quarantine; never run scripts."""
        path = Path(source_file).expanduser()
        descriptor = None
        try:
            flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
            if os.name == "posix":
                flags |= getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(path, flags)
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("skill_source_must_be_private_regular_file")
            if info.st_size > 64 * 1024:
                raise ValueError("skill_source_exceeds_64KiB")
            with os.fdopen(descriptor, "rb") as handle:
                descriptor = None
                raw = handle.read(64 * 1024 + 1)
            if len(raw) > 64 * 1024:
                raise ValueError("skill_source_exceeds_64KiB")
        except OSError as exc:
            raise ValueError("skill_source_must_be_regular_non_symlink_file") from exc
        finally:
            if descriptor is not None:
                os.close(descriptor)
        if not isinstance(repository, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repository
        ):
            raise ValueError("invalid_source_repository")
        if not isinstance(source_path, str) or not _PATH_RE.fullmatch(source_path):
            raise ValueError("invalid_source_path")
        parts = Path(source_path).parts
        if source_path.startswith("/") or any(part in {".", ".."} for part in parts):
            raise ValueError("source_path_must_be_relative_and_contained")
        if not isinstance(commit, str) or not _COMMIT_RE.fullmatch(commit):
            raise ValueError("source_commit_must_be_immutable_git_sha")
        if not isinstance(license_id, str) or not 1 <= len(license_id) <= 80:
            raise ValueError("invalid_license_identifier")
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 160:
            raise ValueError("actor_identity_required")
        if dependency_manifest_inventory is not None:
            if not isinstance(dependency_manifest_inventory, dict):
                raise ValueError("invalid_dependency_manifest_inventory")
            try:
                encoded_inventory = json.dumps(
                    dependency_manifest_inventory, ensure_ascii=False,
                    allow_nan=False, separators=(",", ":"),
                ).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise ValueError("invalid_dependency_manifest_inventory") from exc
            if len(encoded_inventory) > 64 * 1024:
                raise ValueError("dependency_manifest_inventory_too_large")
            dependency_manifest_inventory = json.loads(encoded_inventory)
        manifest = read_skill_pack_bytes(raw, path.suffix)
        digest = hashlib.sha256(raw).hexdigest()
        now = _now()
        record = {
            "schema_version": 1,
            "skill_id": skill_id,
            "name": manifest["name"],
            "description": manifest["description"],
            "instructions": manifest["instructions"],
            "risk": "high",
            "upstream_metadata": manifest.get("upstream_metadata", {}),
            "source": {
                "repository": repository,
                "path": source_path,
                "commit": commit.lower(),
                "content_sha256": digest,
                "format": manifest.get("source_format", "json"),
                "license": license_id,
                **({"dependency_manifest_inventory": dependency_manifest_inventory}
                   if dependency_manifest_inventory is not None else {}),
            },
            "trust_state": "quarantined",
            "created_at": now,
            "updated_at": now,
            "review": None,
            "audit": [{"action": "staged", "actor": actor.strip(), "at": now}],
        }
        target = self._path(skill_id)
        with self._transaction_lock():
            if require_existing and not target.exists():
                raise FileNotFoundError("external_skill_not_found")
            if target.exists():
                existing = self.get(skill_id)
                same_content = existing.get("source", {}).get("content_sha256") == digest
                if same_content and existing.get("trust_state") != "removed":
                    return existing
                if replace_existing is not True:
                    raise FileExistsError("external_skill_id_already_exists")
                previous = existing.get("previous_versions", [])
                if not isinstance(previous, list) or len(previous) >= 100:
                    raise RuntimeError("external_skill_version_history_limit_reached")
                previous = list(previous)
                previous.append({
                    "content_sha256": existing.get("source", {}).get("content_sha256"),
                    "commit": existing.get("source", {}).get("commit"),
                    "trust_state": existing.get("trust_state"),
                    "updated_at": existing.get("updated_at"),
                })
                record["previous_versions"] = previous
                prior_audit = existing.get("audit", [])
                if not isinstance(prior_audit, list) or len(prior_audit) > 997:
                    raise ValueError("external_skill_audit_history_invalid_or_full")
                record["audit"] = list(prior_audit) + [
                    {"action": "updated", "actor": actor.strip(), "at": now,
                     "previous_sha256": existing.get("source", {}).get("content_sha256")},
                    {"action": "staged", "actor": actor.strip(), "at": now},
                ]
            _atomic_json(target, record)
        return record

    def stage(
        self, source_file: str | Path, *, skill_id: str, repository: str,
        source_path: str, commit: str, license_id: str = "UNKNOWN",
        actor: str = "system",
        dependency_manifest_inventory: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._stage(
            source_file, skill_id=skill_id, repository=repository,
            source_path=source_path, commit=commit, license_id=license_id,
            actor=actor, replace_existing=False, require_existing=False,
            dependency_manifest_inventory=dependency_manifest_inventory,
        )

    def update(
        self, source_file: str | Path, *, skill_id: str, repository: str,
        source_path: str, commit: str, license_id: str = "UNKNOWN",
        confirm: bool = False, actor: str = "system",
        dependency_manifest_inventory: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Replace a catalog version, reset trust to quarantine, and retain digest history."""
        if confirm is not True:
            raise PermissionError("explicit_skill_update_confirmation_required")
        return self._stage(
            source_file, skill_id=skill_id, repository=repository,
            source_path=source_path, commit=commit, license_id=license_id,
            actor=actor, replace_existing=True, require_existing=True,
            dependency_manifest_inventory=dependency_manifest_inventory,
        )

    def remove(self, skill_id: str, *, actor: str, confirm: bool = False) -> dict[str, Any]:
        """Tombstone a catalog record and erase imported instructions while retaining provenance."""
        if confirm is not True:
            raise PermissionError("explicit_skill_remove_confirmation_required")
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 160:
            raise ValueError("actor_identity_required")
        with self._transaction_lock():
            record = self.get(skill_id)
            if record.get("trust_state") == "removed":
                return record
            record["instructions"] = ""
            record["trust_state"] = "removed"
            self._audit(record, "removed", actor.strip())
            _atomic_json(self._path(skill_id), record)
            return record

    def list(self, *, trust_state: str | None = None) -> list[dict[str, Any]]:
        if trust_state is not None and trust_state not in _ALLOWED_STATES:
            raise ValueError("invalid_trust_state")
        records = []
        if not self.directory.exists():
            return records
        for path in sorted(self.directory.glob("*.json")):
            try:
                record = _read_json(path)
                skill_id = record.get("skill_id")
                if (
                    record.get("schema_version") != 1
                    or not isinstance(skill_id, str)
                    or self._path(skill_id) != path
                    or record.get("trust_state") not in _ALLOWED_STATES
                ):
                    continue
                if trust_state is None or record["trust_state"] == trust_state:
                    # Listing is metadata-only; instructions are not needed by callers.
                    records.append({key: value for key, value in record.items() if key != "instructions"})
            except ValueError:
                continue
        return records

    def get(self, skill_id: str) -> dict[str, Any]:
        record = _read_json(self._path(skill_id))
        if record.get("schema_version") != 1 or record.get("skill_id") != skill_id:
            raise ValueError("catalog_record_identity_mismatch")
        return record

    def review(
        self,
        skill_id: str,
        *,
        reviewer: str,
        security_reviewed: bool,
        license_reviewed: bool,
        note: str,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Mark a quarantined import reviewed; no execution is enabled."""
        if confirm is not True:
            raise PermissionError("explicit_review_confirmation_required")
        if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 160:
            raise ValueError("reviewer_identity_required")
        if security_reviewed is not True or license_reviewed is not True:
            raise PermissionError("security_and_license_review_required")
        if not isinstance(note, str) or not note.strip() or len(note) > 2000:
            raise ValueError("bounded_review_note_required")
        with self._transaction_lock():
            record = self.get(skill_id)
            if record.get("trust_state") != "quarantined":
                raise ValueError("only_quarantined_skills_can_be_reviewed")
            record["trust_state"] = "reviewed"
            record["review"] = {
                "reviewer": reviewer.strip(),
                "security_reviewed": True,
                "license_reviewed": True,
                "note": note.strip(),
                "at": _now(),
            }
            self._audit(record, "reviewed", reviewer.strip())
            _atomic_json(self._path(skill_id), record)
            return record

    def enable(self, skill_id: str, *, actor: str, confirm: bool = False) -> dict[str, Any]:
        """Explicitly enable a reviewed skill; does not execute or load it."""
        if confirm is not True:
            raise PermissionError("explicit_enable_confirmation_required")
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 160:
            raise ValueError("actor_identity_required")
        with self._transaction_lock():
            record = self.get(skill_id)
            if record.get("trust_state") != "reviewed" or not isinstance(record.get("review"), dict):
                raise PermissionError("skill_requires_completed_review")
            record["trust_state"] = "enabled"
            self._audit(record, "enabled", actor.strip())
            _atomic_json(self._path(skill_id), record)
            return record

    def disable(self, skill_id: str, *, actor: str, confirm: bool = False) -> dict[str, Any]:
        return self._change_state(skill_id, "disabled", actor=actor, confirm=confirm,
                                  allowed={"enabled", "reviewed"})

    def revoke(self, skill_id: str, *, actor: str, confirm: bool = False) -> dict[str, Any]:
        return self._change_state(skill_id, "revoked", actor=actor, confirm=confirm,
                                  allowed={"enabled", "disabled", "reviewed", "quarantined"})

    def _change_state(self, skill_id, target, *, actor, confirm, allowed):
        if confirm is not True:
            raise PermissionError("explicit_state_change_confirmation_required")
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 160:
            raise ValueError("actor_identity_required")
        with self._transaction_lock():
            record = self.get(skill_id)
            if record.get("trust_state") not in allowed:
                raise ValueError("invalid_skill_lifecycle_transition")
            record["trust_state"] = target
            self._audit(record, target, actor.strip())
            _atomic_json(self._path(skill_id), record)
            return record

    @staticmethod
    def _audit(record, action, actor):
        events = record.setdefault("audit", [])
        if not isinstance(events, list) or len(events) >= 1000:
            raise RuntimeError("skill_audit_history_limit_reached")
        events.append({"action": action, "actor": actor, "at": _now()})
        record["updated_at"] = _now()
