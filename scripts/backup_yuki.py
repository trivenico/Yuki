#!/usr/bin/env python3
"""Create a verified, SQLite-consistent local backup of Yuki data.

SQLite databases are copied through sqlite3.Connection.backup(), so committed
WAL contents are included without copying live database files or sidecars.
All other files are copied as regular files. Symlinks and special files fail
closed. Archives are validated before atomic publication.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import time
import zipfile

_DATABASE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
_ARCHIVE_PREFIX = "yuki-data-"
_MANIFEST = "_YUKI_BACKUP_MANIFEST.json"


def _is_database(path: Path) -> bool:
    return path.suffix.lower() in _DATABASE_SUFFIXES


def _is_sqlite_sidecar(path: Path) -> bool:
    for suffix in ("-wal", "-shm", "-journal"):
        if path.name.lower().endswith(suffix):
            database = path.with_name(path.name[:-len(suffix)])
            return _is_database(database) and database.is_file() and not database.is_symlink()
    return False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_regular_file(source: Path, destination: Path, expected: os.stat_result) -> None:
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(source, flags)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise RuntimeError('backup_source_changed_during_snapshot')
        if (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino):
            raise RuntimeError('backup_source_changed_during_snapshot')
        with os.fdopen(descriptor, 'rb', closefd=False) as source_stream:
            with destination.open('xb') as target_stream:
                shutil.copyfileobj(source_stream, target_stream, length=1024 * 1024)
        after = os.fstat(descriptor)
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
            opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns
        ):
            destination.unlink(missing_ok=True)
            raise RuntimeError('backup_source_changed_during_snapshot')
    finally:
        os.close(descriptor)


def _fsync_directory(directory: Path) -> None:
    if os.name != 'posix':
        return
    descriptor = os.open(directory, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)

def _copy_sqlite(source: Path, destination: Path, expected: os.stat_result) -> None:
    # Hold a no-follow descriptor and compare path identity around SQLite's
    # own online-backup API. A replacement during the operation aborts the
    # whole staging snapshot before anything is published.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(source, flags)
    reader = None
    writer = None
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise RuntimeError("backup_source_changed_during_snapshot")
        if (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino):
            raise RuntimeError("backup_source_changed_during_snapshot")
        current = source.lstat()
        if stat.S_ISLNK(current.st_mode) or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
            raise RuntimeError("backup_source_changed_during_snapshot")
        source_uri = source.resolve(strict=True).as_uri() + "?mode=ro"
        reader = sqlite3.connect(source_uri, uri=True, timeout=10.0)
        writer = sqlite3.connect(destination, timeout=10.0)
        reader.backup(writer, pages=256, sleep=0.05)
        result = writer.execute("PRAGMA quick_check").fetchall()
        if not result or any(not row or row[0] != "ok" for row in result):
            raise RuntimeError("sqlite_backup_integrity_check_failed")
        writer.commit()
        after = os.fstat(descriptor)
        current = source.lstat()
        if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
            opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns
        ) or stat.S_ISLNK(current.st_mode) or (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
            raise RuntimeError("backup_source_changed_during_snapshot")
    finally:
        if writer is not None:
            writer.close()
        if reader is not None:
            reader.close()
        os.close(descriptor)
    if os.name == "posix":
        destination.chmod(0o600)


def _snapshot_tree(source: Path, staging: Path) -> list[dict[str, object]]:
    source_name = source.name or "YukiData"
    target_root = staging / source_name
    target_root.mkdir(mode=0o700)
    records: list[dict[str, object]] = []
    for current, dirs, files in os.walk(source, topdown=True, followlinks=False):
        current_path = Path(current)
        relative_dir = current_path.relative_to(source)
        output_dir = target_root / relative_dir
        output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        dirs.sort()
        files.sort()
        for name in tuple(dirs):
            entry = current_path / name
            info = entry.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise RuntimeError("backup_source_contains_unsafe_directory")
        for name in files:
            entry = current_path / name
            info = entry.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RuntimeError("backup_source_contains_unsafe_file")
            relative = (relative_dir / name).as_posix()
            output = output_dir / name
            if _is_database(entry):
                _copy_sqlite(entry, output, info)
                kind = "sqlite_snapshot"
            elif _is_sqlite_sidecar(entry):
                # SQLite backup API captures committed WAL state. Raw sidecars
                # must never be copied independently into the archive.
                continue
            else:
                _copy_regular_file(entry, output, info)
                if os.name == "posix":
                    output.chmod(0o600)
                kind = "file"
            records.append({
                "path": relative,
                "kind": kind,
                "size": output.stat().st_size,
                "sha256": _sha256(output),
            })
    return records


def create_backup(source: str | Path, destination: str | Path, *, retention_days: int = 14) -> Path:
    source_arg = Path(source).expanduser()
    if source_arg.is_symlink() or not source_arg.is_dir():
        raise ValueError("backup_source_must_be_a_real_directory")
    source_path = source_arg.resolve(strict=True)
    destination_arg = Path(destination).expanduser()
    destination_arg.mkdir(mode=0o700, parents=True, exist_ok=True)
    if destination_arg.is_symlink():
        raise ValueError("backup_destination_must_not_be_a_symlink")
    destination_path = destination_arg.resolve(strict=True)
    if destination_path == source_path or source_path in destination_path.parents or destination_path in source_path.parents:
        raise ValueError("backup_source_and_destination_must_be_separate")
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or not 1 <= retention_days <= 3650:
        raise ValueError("backup_retention_days_invalid")

    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    descriptor, temporary_name = tempfile.mkstemp(prefix=".yuki-backup-", suffix=".zip.tmp", dir=destination_path)
    os.close(descriptor)
    temporary = Path(temporary_name)
    # The unique staging token prevents same-second concurrent runs from
    # replacing one another's published archive.
    unique_token = temporary.name.removeprefix(".yuki-backup-").removesuffix(".zip.tmp")
    archive = destination_path / f"{_ARCHIVE_PREFIX}{stamp}_{unique_token}.zip"
    try:
        with tempfile.TemporaryDirectory(prefix=".yuki-snapshot-", dir=destination_path) as work:
            staging = Path(work)
            records = _snapshot_tree(source_path, staging)
            manifest = {
                "schema_version": 1,
                "created_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "source_name": source_path.name,
                "files": sorted(records, key=lambda item: str(item["path"]).casefold()),
            }
            (staging / _MANIFEST).write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
                for item in sorted(staging.rglob("*")):
                    if item.is_file():
                        bundle.write(item, item.relative_to(staging).as_posix())
            with zipfile.ZipFile(temporary, "r") as bundle:
                bad_member = bundle.testzip()
                if bad_member is not None:
                    raise RuntimeError("backup_archive_validation_failed")
                if _MANIFEST not in bundle.namelist():
                    raise RuntimeError("backup_manifest_missing")
            # Verify manifest schema, membership, hashes and SQLite integrity
            # before the archive becomes visible as a completed backup.
            if __package__:
                from .verify_yuki_backup import verify_backup
            else:  # Support direct `python scripts/backup_yuki.py` execution.
                from verify_yuki_backup import verify_backup
            verify_backup(temporary)
        if os.name == "posix":
            temporary.chmod(0o600)
            with temporary.open("rb+") as completed_archive:
                os.fsync(completed_archive.fileno())
        os.replace(temporary, archive)
        _fsync_directory(destination_path)
        cutoff = time.time() - retention_days * 86400
        for candidate in destination_path.glob(_ARCHIVE_PREFIX + "*.zip"):
            try:
                if candidate.is_file() and not candidate.is_symlink() and candidate.stat().st_mtime < cutoff:
                    candidate.unlink()
            except OSError:
                # Retention cleanup must not invalidate the newly published backup.
                continue
        return archive
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Create a verified Yuki data backup with consistent SQLite snapshots.")
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--retention-days", type=int, default=int(os.environ.get("YUKI_BACKUP_RETENTION_DAYS", "14")))
    args = parser.parse_args()
    try:
        archive = create_backup(args.source, args.destination, retention_days=args.retention_days)
    except Exception as exc:
        print(f"Yuki backup failed ({type(exc).__name__}): {exc}")
        return 1
    print(f"Verified backup created: {archive}")
    print("SQLite databases were snapshotted with the SQLite backup API; protect the archive on encrypted storage.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
