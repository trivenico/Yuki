"""Cross-process locks and durable atomic JSON writes for local Yuki stores.

Atomic replacement prevents partial files; the adjacent lock coordinates the
entire read-modify-write transaction across threads and processes. This module
does not provide encryption and assumes the parent directory is private.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import stat
import tempfile
from threading import RLock
from typing import Any

from core.portable_paths import ensure_private_directory


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object while rejecting ambiguous duplicate keys."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _finite_json_float(value: str) -> float:
    """Reject exponent overflow instead of admitting an infinite float."""
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite JSON numbers are not permitted")
    return parsed


def _reject_json_constant(_value: str) -> None:
    """Reject non-standard NaN and Infinity tokens accepted by json.loads."""
    raise ValueError("non-finite JSON numbers are not permitted")


def strict_json_loads(value: str) -> Any:
    """Parse standards-compliant JSON without duplicate keys or non-finite values."""
    return json.loads(
        value,
        object_pairs_hook=_unique_json_object,
        parse_float=_finite_json_float,
        parse_constant=_reject_json_constant,
    )

_THREAD_LOCKS: dict[str, RLock] = {}
_THREAD_LOCKS_GUARD = RLock()


def _thread_lock(path: Path) -> RLock:
    key = str(path.resolve())
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(key, RLock())


@contextmanager
def file_lock(path: str | Path):
    """Exclusively lock a path using a sibling .lock file.

    POSIX uses flock; Windows uses a one-byte msvcrt region lock. The process-
    local lock also serializes multiple store instances in the same process.
    Lock files are regular, single-link files and owner-only on POSIX.
    """
    target = Path(path).expanduser()
    parent = target.parent.resolve()
    ensure_private_directory(parent)
    lock_path = parent / (target.name + ".lock")
    thread_lock = _thread_lock(lock_path)
    with thread_lock:
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            flags |= getattr(os, "O_NOFOLLOW", 0)
        elif lock_path.is_symlink():
            raise RuntimeError("Local store lock path must not be a symbolic link.")
        try:
            descriptor = os.open(lock_path, flags, 0o600)
        except OSError as exc:
            raise RuntimeError("Could not open the local store lock.") from exc
        locked = False
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RuntimeError("Local store lock must be a regular single-link file.")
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
            yield
        finally:
            try:
                if locked:
                    if os.name == "posix":
                        import fcntl
                        fcntl.flock(descriptor, fcntl.LOCK_UN)
                    else:
                        import msvcrt
                        os.lseek(descriptor, 0, os.SEEK_SET)
                        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            finally:
                # A failed unlock must never leak the OS file descriptor.
                os.close(descriptor)


def atomic_write_json(path: str | Path, value: Any, *, indent: int = 2) -> None:
    """Durably replace a JSON file without exposing a partial write.

    If the parent-directory fsync fails after os.replace succeeds, the new
    file may already be visible but its crash durability is uncertain. Callers
    must reread the target before retrying non-idempotent work.
    """
    target = Path(path).expanduser()
    ensure_private_directory(target.parent)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix="." + target.name + "-", suffix=".tmp", dir=str(target.parent)
    )
    try:
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        handle = os.fdopen(descriptor, "w", encoding="utf-8")
        descriptor = None  # Ownership transferred to the file object.
        with handle:
            json.dump(value, handle, ensure_ascii=False, indent=indent, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, target)
        if os.name == "posix":
            directory_fd = os.open(target.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if descriptor is not None:
            os.close(descriptor)
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
