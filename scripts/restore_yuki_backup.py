#!/usr/bin/env python3
"""Safely restore a verified Yuki backup into a new, absent data directory.

The command never overwrites an existing destination. It extracts into a
private sibling staging directory, rechecks every member while writing,
validates restored SQLite databases, then atomically renames the staged tree.
"""
from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import stat
import sys
import tempfile
import zipfile

try:
    from .verify_yuki_backup import (
        BackupVerificationError,
        _MANIFEST,
        _strict_manifest_loads,
        verify_backup,
    )
except ImportError:  # Direct: python scripts/restore_yuki_backup.py
    from verify_yuki_backup import (
        BackupVerificationError,
        _MANIFEST,
        _strict_manifest_loads,
        verify_backup,
    )


def _publish_directory_no_replace(source: Path, destination: Path) -> None:
    """Atomically publish a directory without replacing any existing path."""
    if os.name == "nt":
        # Windows MoveFile semantics used by os.rename fail if destination exists.
        os.rename(source, destination)
        return
    if sys.platform.startswith("linux"):
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is None:
            raise OSError(errno.ENOTSUP, "atomic no-replace directory rename is unavailable")
        renameat2.argtypes = (
            ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint
        )
        renameat2.restype = ctypes.c_int
        result = renameat2(
            -100, os.fsencode(source), -100, os.fsencode(destination), 1
        )  # AT_FDCWD, RENAME_NOREPLACE
        if result != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(destination))
        return
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        renamex_np = getattr(libc, "renamex_np", None)
        if renamex_np is None:
            raise OSError(errno.ENOTSUP, "atomic no-replace directory rename is unavailable")
        renamex_np.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        renamex_np.restype = ctypes.c_int
        if renamex_np(os.fsencode(source), os.fsencode(destination), 0x00000004) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(destination))
        return
    raise OSError(errno.ENOTSUP, "atomic no-replace directory rename is unsupported")


def _fsync_directory(path: Path) -> None:
    if os.name != "posix":
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_tree_directories(root: Path) -> None:
    if os.name != "posix":
        return
    directories = [Path(current) for current, _dirs, _files in os.walk(root)]
    for directory in reversed(directories):
        _fsync_directory(directory)


def _regular_archive(path: Path) -> tuple[os.stat_result, int]:
    if path.is_symlink():
        raise ValueError("restore_archive_must_be_a_regular_file")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("restore_archive_must_be_a_regular_file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    opened = os.fstat(descriptor)
    if (
        not stat.S_ISREG(opened.st_mode)
        or opened.st_nlink != 1
        or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
    ):
        os.close(descriptor)
        raise ValueError("restore_archive_changed_during_open")
    return opened, descriptor


def _validate_destination(destination: str | Path) -> tuple[Path, Path]:
    requested = Path(destination).expanduser()
    if not requested.name or requested.name in {".", ".."}:
        raise ValueError("restore_destination_invalid")
    parent_arg = requested.parent
    if parent_arg.is_symlink() or not parent_arg.is_dir():
        raise ValueError("restore_destination_parent_must_be_a_real_directory")
    parent = parent_arg.resolve(strict=True)
    target = parent / requested.name
    if target.exists() or target.is_symlink():
        raise FileExistsError("restore_destination_already_exists")
    return parent, target


def restore_backup(archive_path: str | Path, destination: str | Path) -> Path:
    """Restore *archive_path* into a new destination directory without overwrite."""
    archive = Path(archive_path).expanduser()
    initial, descriptor = _regular_archive(archive)
    os.close(descriptor)

    # Verify the entire untrusted archive before allocating extraction output.
    report = verify_backup(archive)
    parent, target = _validate_destination(destination)
    if target.name != report["source_name"]:
        raise ValueError("restore_destination_name_must_match_backup_source")

    staging = Path(tempfile.mkdtemp(prefix=".yuki-restore-", dir=parent))
    if os.name == "posix":
        staging.chmod(0o700)
    published = False
    try:
        # Reopen without following symlinks and ensure the archive identity did
        # not change between verification and extraction.
        opened, archive_fd = _regular_archive(archive)
        if (
            opened.st_dev, opened.st_ino, opened.st_size,
            opened.st_mtime_ns, opened.st_ctime_ns,
        ) != (
            initial.st_dev, initial.st_ino, initial.st_size,
            initial.st_mtime_ns, initial.st_ctime_ns,
        ):
            os.close(archive_fd)
            raise ValueError("restore_archive_changed_after_verification")
        with os.fdopen(archive_fd, "rb") as archive_stream:
            with zipfile.ZipFile(archive_stream, "r") as bundle:
                try:
                    manifest = _strict_manifest_loads(
                        bundle.read(_MANIFEST).decode("utf-8")
                    )
                except (UnicodeError, ValueError, RecursionError, OSError) as exc:
                    raise BackupVerificationError("backup_manifest_invalid") from exc
                if not isinstance(manifest, dict) or manifest.get("source_name") != target.name:
                    raise BackupVerificationError("backup_manifest_invalid")

                root = staging / target.name
                root.mkdir(mode=0o700)
                records = manifest.get("files")
                if not isinstance(records, list) or len(records) != report["file_count"]:
                    raise BackupVerificationError("backup_manifest_invalid")

                seen: set[str] = set()
                for record in records:
                    if not isinstance(record, dict):
                        raise BackupVerificationError("backup_manifest_record_invalid")
                    relative = record.get("path")
                    size = record.get("size")
                    digest = record.get("sha256")
                    kind = record.get("kind")
                    if (
                        not isinstance(relative, str)
                        or not relative
                        or PurePosixPath(relative).is_absolute()
                        or PurePosixPath(relative).as_posix() != relative
                        or any(part in {"", ".", ".."} for part in PurePosixPath(relative).parts)
                        or isinstance(size, bool) or not isinstance(size, int) or size < 0
                        or not isinstance(digest, str) or len(digest) != 64
                        or kind not in {"file", "sqlite_snapshot"}
                    ):
                        raise BackupVerificationError("backup_manifest_record_invalid")
                    if relative in seen:
                        raise BackupVerificationError("backup_manifest_duplicate_path")
                    seen.add(relative)
                    member = f"{target.name}/{relative}"
                    output = root.joinpath(*PurePosixPath(relative).parts)
                    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
                    flags |= getattr(os, "O_NOFOLLOW", 0)
                    file_fd = os.open(output, flags, 0o600)
                    digest_state = hashlib.sha256()
                    copied = 0
                    try:
                        with os.fdopen(file_fd, "wb") as stream:
                            with bundle.open(member, "r") as source:
                                while True:
                                    chunk = source.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    copied += len(chunk)
                                    if copied > size:
                                        raise BackupVerificationError("backup_member_size_mismatch")
                                    digest_state.update(chunk)
                                    stream.write(chunk)
                            if copied != size:
                                raise BackupVerificationError("backup_member_size_mismatch")
                            stream.flush()
                            if os.name == "posix":
                                os.fsync(stream.fileno())
                        if digest_state.hexdigest() != digest:
                            raise BackupVerificationError("backup_member_digest_mismatch")
                        if kind == "sqlite_snapshot":
                            connection = sqlite3.connect(
                                output.resolve().as_uri() + "?mode=ro",
                                uri=True,
                                timeout=10.0,
                            )
                            try:
                                rows = connection.execute("PRAGMA quick_check").fetchall()
                                if not rows or any(not row or row[0] != "ok" for row in rows):
                                    raise BackupVerificationError("backup_sqlite_integrity_check_failed")
                            finally:
                                connection.close()
                    except BaseException:
                        output.unlink(missing_ok=True)
                        raise
                    if os.name == "posix":
                        output.chmod(0o600)

                # No implicit directory/file entries are accepted in the ZIP;
                # the verifier already proved exact manifest membership.
                if len(seen) != report["file_count"]:
                    raise BackupVerificationError("backup_manifest_membership_mismatch")
                _fsync_tree_directories(root)
        # Atomic activation only to a previously absent sibling destination.
        _publish_directory_no_replace(staging / target.name, target)
        _fsync_directory(parent)
        published = True
        return target
    finally:
        if not published:
            shutil.rmtree(staging, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Restore a verified Yuki backup into a new, absent data directory."
    )
    parser.add_argument("archive", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        restored = restore_backup(args.archive, args.destination)
    except Exception as exc:
        print(f"Yuki restore failed ({type(exc).__name__}): {exc}")
        return 1
    print(f"Verified Yuki backup restored to: {restored}")
    print("The existing destination was never overwritten.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
