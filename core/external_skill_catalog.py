"""Metadata-only, quarantined catalogue for imported third-party skill guidance.

This module never imports or executes skill code. Imported content remains
quarantined until a human reviewer records security and license review, then
explicitly enables it. Runtime loading is intentionally a separate later step.
"""
from __future__ import annotations

import hashlib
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
from core.json_file_store import file_lock
from core.skill_packs import read_skill_pack_bytes

_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,95}$")
_COMMIT_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_PATH_RE = re.compile(r"^[A-Za-z0-9_.@/-]{1,240}$")
_LICENSE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+() _-]{0,79}$")
_ALLOWED_STATES = {"quarantined", "reviewed", "enabled", "disabled", "revoked"}
_LOCK = RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_reparse_point(info) -> bool:
    """Reject symlinks and Windows reparse points (including junction-like paths)."""
    attributes = getattr(info, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & reparse_flag)


def _same_file_identity(left, right) -> bool:
    """Compare the pinned directory entry with the opened file descriptor."""
    return (
        getattr(left, "st_dev", None) == getattr(right, "st_dev", None)
        and getattr(left, "st_ino", None) == getattr(right, "st_ino", None)
    )


def _open_readonly_no_follow(path: Path) -> int:
    """Open a regular file without following POSIX symlinks or Windows reparse points."""
    if os.name != "nt":
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        return os.open(path, flags)

    # Windows has no os.O_NOFOLLOW. Open the reparse point itself, inspect
    # its handle attributes, then transfer that exact handle to a Python fd.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation_time", _FileTime),
            ("last_access_time", _FileTime),
            ("last_write_time", _FileTime),
            ("volume_serial_number", wintypes.DWORD),
            ("file_size_high", wintypes.DWORD),
            ("file_size_low", wintypes.DWORD),
            ("number_of_links", wintypes.DWORD),
            ("file_index_high", wintypes.DWORD),
            ("file_index_low", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    get_information = kernel32.GetFileInformationByHandle
    get_information.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ByHandleFileInformation)]
    get_information.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    generic_read = 0x80000000
    share_read_write_delete = 0x00000001 | 0x00000002 | 0x00000004
    open_existing = 3
    open_reparse_point = 0x00200000
    reparse_attribute = 0x00000400
    handle = create_file(
        str(path), generic_read, share_read_write_delete, None,
        open_existing, open_reparse_point, None,
    )
    invalid_handle = wintypes.HANDLE(-1).value
    if handle == invalid_handle:
        error = ctypes.get_last_error()
        raise OSError(error, "CreateFileW failed to open file without following reparse points")

    try:
        information = _ByHandleFileInformation()
        if not get_information(handle, ctypes.byref(information)):
            error = ctypes.get_last_error()
            raise OSError(error, "GetFileInformationByHandle failed")
        if information.attributes & reparse_attribute:
            raise OSError("Windows reparse points are not permitted")
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except Exception:
        close_handle(handle)
        raise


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
        # O_NOFOLLOW is not available on Windows. Check the directory entry
        # before and after opening, including FILE_ATTRIBUTE_REPARSE_POINT,
        # and bind the open descriptor to the same file identity.
        entry_before = os.lstat(path)
        if _is_reparse_point(entry_before):
            raise ValueError("catalog_record_reparse_point")
        descriptor = _open_readonly_no_follow(path)
        info = os.fstat(descriptor)
        entry_after = os.lstat(path)
        if (
            _is_reparse_point(entry_after)
            or not _same_file_identity(entry_before, entry_after)
            or not _same_file_identity(info, entry_after)
        ):
            raise ValueError("catalog_record_path_changed_during_open")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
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
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


class ExternalSkillCatalog:
    """Local metadata registry; it does not grant runtime execution capability."""

    def __init__(self, directory: str | Path | None = None):
        requested_directory = (
            Path(directory).expanduser() if directory else data_root() / "external_skill_catalog"
        )
        if requested_directory.is_symlink():
            raise ValueError("external_skill_catalog_directory_unsafe")
        self.directory = requested_directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        if not self.directory.is_dir():
            raise ValueError("external_skill_catalog_directory_unsafe")
        if os.name == "posix":
            self.directory.chmod(0o700)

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

    def stage(
        self,
        source_file: str | Path,
        *,
        skill_id: str,
        repository: str,
        source_path: str,
        commit: str,
        license_id: str = "UNKNOWN",
    ) -> dict[str, Any]:
        """Parse metadata/content and place it in quarantine; never run scripts."""
        path = Path(source_file).expanduser()
        descriptor = None
        try:
            entry_before = os.lstat(path)
            if _is_reparse_point(entry_before):
                raise ValueError("skill_source_reparse_point")
            descriptor = _open_readonly_no_follow(path)
            info = os.fstat(descriptor)
            entry_after = os.lstat(path)
            if (
                _is_reparse_point(entry_after)
                or not _same_file_identity(entry_before, entry_after)
                or not _same_file_identity(info, entry_after)
            ):
                raise ValueError("skill_source_path_changed_during_open")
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
        if (
            not isinstance(license_id, str)
            or not _LICENSE_RE.fullmatch(license_id)
            or license_id != license_id.strip()
        ):
            raise ValueError("invalid_license_identifier")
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
            },
            "trust_state": "quarantined",
            "created_at": now,
            "updated_at": now,
            "review": None,
            "audit": [{"action": "staged", "actor": "system", "at": now}],
        }
        target = self._path(skill_id)
        # Atomic replacement protects readers from partial files, while this
        # shared cross-process lock protects the read/check/write transaction.
        # Without it, concurrent staging of one ID can silently replace provenance.
        with _LOCK:
            with file_lock(self.directory / ".catalog"):
                if target.exists():
                    existing = self.get(skill_id)
                    if existing.get("source", {}).get("content_sha256") == digest:
                        return existing
                    raise FileExistsError("external_skill_id_already_exists")
                _atomic_json(target, record)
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
        with _LOCK:
            with file_lock(self.directory / ".catalog"):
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
        with _LOCK:
            with file_lock(self.directory / ".catalog"):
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
        with _LOCK:
            with file_lock(self.directory / ".catalog"):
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
