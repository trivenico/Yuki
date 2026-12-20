#!/usr/bin/env python3
"""Verify a Yuki backup archive without extracting untrusted paths."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sqlite3
import tempfile
import unicodedata
from pathlib import Path, PurePosixPath
import zipfile

_MANIFEST = "_YUKI_BACKUP_MANIFEST.json"
_MAX_MANIFEST_BYTES = 8 * 1024 * 1024
_MAX_FILES = 100_000
_MAX_TOTAL_BYTES = 1 << 40  # 1 TiB safety ceiling; archives remain local inputs.
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
    *(f"COM{i}" for i in ("¹", "²", "³")),
    *(f"LPT{i}" for i in ("¹", "²", "³")),
}
_WINDOWS_FORBIDDEN = set('<>:"\\\\|?*')


class BackupVerificationError(ValueError):
    """The archive is malformed, incomplete, or fails its integrity checks."""


def _portable_path_key(name: str) -> tuple[str, ...]:
    """Validate a ZIP path on Windows and POSIX and return its collision key."""
    if (
        not isinstance(name, str) or not name or name.startswith("/")
        or "\\" in name or "\x00" in name
    ):
        raise BackupVerificationError("backup_archive_contains_unsafe_member")
    parts = name.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise BackupVerificationError("backup_archive_contains_unsafe_member")
    for part in parts:
        if (
            part.endswith((".", " "))
            or unicodedata.normalize("NFC", part) != part
            or any(ord(char) < 32 or char in _WINDOWS_FORBIDDEN for char in part)
            or part.split(".", 1)[0].rstrip(". ").upper() in _WINDOWS_RESERVED_NAMES
        ):
            raise BackupVerificationError("backup_archive_contains_unsafe_member")
    return tuple(part.casefold() for part in parts)


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous duplicate keys in untrusted backup manifests."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _finite_json_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite JSON number")
    return parsed


def _reject_json_constant(_value: str) -> None:
    raise ValueError("non-finite JSON number")


def _strict_manifest_loads(value: str) -> object:
    return json.loads(
        value,
        object_pairs_hook=_unique_json_object,
        parse_float=_finite_json_float,
        parse_constant=_reject_json_constant,
    )


def _safe_member(info: zipfile.ZipInfo) -> None:
    name = info.filename
    path = PurePosixPath(name)
    if (
        not name or name.startswith("/") or "\\\\" in name
        or path.is_absolute() or str(path) != name
        or ((info.external_attr >> 16) & 0o170000 not in {0, 0o100000})
        or info.is_dir()
        or info.flag_bits & 0x1
    ):
        raise BackupVerificationError("backup_archive_contains_unsafe_member")
    _portable_path_key(name)


def _check_sqlite(stream, expected_size: int) -> None:
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="yuki-verify-", suffix=".sqlite", delete=False) as target:
            temp_path = Path(target.name)
            copied = 0
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > expected_size:
                    raise BackupVerificationError("backup_member_size_mismatch")
                target.write(chunk)
            target.flush()
        if copied != expected_size:
            raise BackupVerificationError("backup_member_size_mismatch")
        try:
            connection = sqlite3.connect(temp_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10.0)
            try:
                rows = connection.execute("PRAGMA quick_check").fetchall()
                if not rows or any(not row or row[0] != "ok" for row in rows):
                    raise BackupVerificationError("backup_sqlite_integrity_check_failed")
            finally:
                connection.close()
        except sqlite3.Error as exc:
            raise BackupVerificationError("backup_sqlite_integrity_check_failed") from exc
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def verify_backup(archive_path: str | Path) -> dict[str, object]:
    archive = Path(archive_path).expanduser()
    if archive.is_symlink() or not archive.is_file():
        raise BackupVerificationError("backup_archive_must_be_a_regular_file")
    try:
        bundle = zipfile.ZipFile(archive, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupVerificationError("backup_archive_unreadable") from exc

    with bundle:
        infos = bundle.infolist()
        if not infos or len(infos) > _MAX_FILES + 1:
            raise BackupVerificationError("backup_archive_file_count_invalid")
        names = [info.filename for info in infos]
        if len(names) != len(set(names)):
            raise BackupVerificationError("backup_archive_duplicate_member")
        portable_names = [_portable_path_key(name) for name in names]
        portable_name_set = set(portable_names)
        if len(portable_names) != len(portable_name_set):
            raise BackupVerificationError("backup_archive_portable_path_collision")
        # A file path cannot also be a parent directory on any target OS.
        # Reject prefix conflicts such as "data/cache" plus "data/cache/item".
        for path_parts in portable_name_set:
            if any(path_parts[:index] in portable_name_set for index in range(1, len(path_parts))):
                raise BackupVerificationError("backup_archive_file_directory_collision")
        for info in infos:
            _safe_member(info)
        if _MANIFEST not in names:
            raise BackupVerificationError("backup_manifest_missing")
        manifest_info = bundle.getinfo(_MANIFEST)
        if manifest_info.file_size > _MAX_MANIFEST_BYTES:
            raise BackupVerificationError("backup_manifest_too_large")
        try:
            manifest = _strict_manifest_loads(bundle.read(_MANIFEST).decode("utf-8"))
        except (UnicodeError, ValueError, RecursionError, OSError) as exc:
            raise BackupVerificationError("backup_manifest_invalid") from exc
        if (
            not isinstance(manifest, dict)
            or isinstance(manifest.get("schema_version"), bool)
            or not isinstance(manifest.get("schema_version"), int)
            or manifest.get("schema_version") != 1
        ):
            raise BackupVerificationError("backup_manifest_schema_unsupported")
        source_name = manifest.get("source_name")
        records = manifest.get("files")
        if (
            not isinstance(source_name, str) or not source_name
            or "/" in source_name or "\\\\" in source_name or ":" in source_name or source_name in {".", ".."}
            or not isinstance(records, list) or len(records) > _MAX_FILES
        ):
            raise BackupVerificationError("backup_manifest_invalid")
        _portable_path_key(source_name)
        expected_names = {_MANIFEST}
        total_size = 0
        verified = 0
        for record in records:
            if not isinstance(record, dict):
                raise BackupVerificationError("backup_manifest_record_invalid")
            relative = record.get("path")
            kind = record.get("kind")
            size = record.get("size")
            digest = record.get("sha256")
            if (
                not isinstance(relative, str) or not relative
                or "\\\\" in relative or ":" in relative or PurePosixPath(relative).is_absolute()
                or PurePosixPath(relative).as_posix() != relative
                or any(part in {"", ".", ".."} for part in PurePosixPath(relative).parts)
                or kind not in {"file", "sqlite_snapshot"}
                or isinstance(size, bool) or not isinstance(size, int) or size < 0
                or not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            ):
                raise BackupVerificationError("backup_manifest_record_invalid")
            member_name = f"{source_name}/{relative}"
            _portable_path_key(member_name)
            if member_name in expected_names:
                raise BackupVerificationError("backup_manifest_duplicate_path")
            expected_names.add(member_name)
            total_size += size
            if total_size > _MAX_TOTAL_BYTES:
                raise BackupVerificationError("backup_declared_size_limit_exceeded")
            try:
                info = bundle.getinfo(member_name)
            except KeyError as exc:
                raise BackupVerificationError("backup_manifest_member_missing") from exc
            if info.file_size != size:
                raise BackupVerificationError("backup_member_size_mismatch")
            digest_state = hashlib.sha256()
            with bundle.open(info, "r") as stream:
                if kind == "sqlite_snapshot":
                    # Verify bytes and SQLite structure from the same stream.
                    class HashingReader:
                        def read(self, amount=-1):
                            chunk = stream.read(amount)
                            digest_state.update(chunk)
                            return chunk
                    _check_sqlite(HashingReader(), size)
                else:
                    read_size = 0
                    while True:
                        chunk = stream.read(1024 * 1024)
                        if not chunk:
                            break
                        read_size += len(chunk)
                        if read_size > size:
                            raise BackupVerificationError("backup_member_size_mismatch")
                        digest_state.update(chunk)
                    if read_size != size:
                        raise BackupVerificationError("backup_member_size_mismatch")
            if digest_state.hexdigest() != digest:
                raise BackupVerificationError("backup_member_digest_mismatch")
            verified += 1
        if set(names) != expected_names:
            raise BackupVerificationError("backup_archive_manifest_membership_mismatch")
        return {
            "verified": True,
            "file_count": verified,
            "total_bytes": total_size,
            "source_name": source_name,
            "schema_version": 1,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify a Yuki backup manifest, hashes, archive safety and SQLite snapshots.")
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    try:
        report = verify_backup(args.archive)
    except Exception as exc:
        print(f"Yuki backup verification failed ({type(exc).__name__}): {exc}")
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
