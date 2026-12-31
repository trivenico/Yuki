"""Stable, private owner identity for the local-only CLI conversation store."""
from __future__ import annotations

from contextlib import contextmanager
import os
import re
import secrets
import stat
from pathlib import Path
from threading import RLock

from core.portable_paths import data_root

_OWNER_ID = re.compile(r"^local-[A-Za-z0-9_-]{24,64}$")
_FILENAME = "local-owner-id"
_LOCK_FILENAME = ".local-owner-id.lock"
_THREAD_LOCK = RLock()


@contextmanager
def _exclusive_identity_lock(directory: Path):
    """Serialize first-run creation across threads and processes on each OS."""
    lock_path = directory / _LOCK_FILENAME
    flags = os.O_RDWR | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    elif lock_path.is_symlink():
        raise RuntimeError("Local Yuki owner identity lock must not be a symlink.")
    fd = os.open(lock_path, flags, 0o600)
    locked = False
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
            raise RuntimeError("Local Yuki owner identity lock must be a private regular file.")
        if os.name != "nt":
            if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
                raise RuntimeError("Local Yuki owner identity lock ownership or permissions are invalid.")
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        else:
            # msvcrt locks a byte range. Ensure byte zero exists before acquiring it;
            # concurrent initializers writing the same zero byte is harmless.
            import msvcrt
            if metadata.st_size == 0:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\\x00")
                os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            locked = True
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _load_or_create_locked(directory: Path) -> str:
    path = directory / _FILENAME
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        value = "local-" + secrets.token_urlsafe(32)
        create_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            create_flags |= os.O_NOFOLLOW
        fd = os.open(path, create_flags, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(value + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            try:
                path.unlink()
            except OSError:
                pass
            raise
        if os.name != "nt":
            directory_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        return value

    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise RuntimeError("Local Yuki owner identity must be a regular file.")
        if metadata.st_nlink != 1:
            raise RuntimeError("Local Yuki owner identity must not have hard links.")
        if metadata.st_size > 256:
            raise RuntimeError("Local Yuki owner identity file is oversized.")
        if os.name != "nt" and metadata.st_mode & 0o077:
            raise RuntimeError("Local Yuki owner identity permissions are too broad; restrict the file to its owner.")
        with os.fdopen(fd, "r", encoding="ascii") as stream:
            value = stream.read(256).strip()
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    if not _OWNER_ID.fullmatch(value):
        raise RuntimeError("Local Yuki owner identity file is invalid; do not delete it unless you intend to orphan local conversations.")
    return value


def load_or_create_local_owner_id(root: str | Path | None = None) -> str:
    """Load or atomically serialize creation of a local conversation ownership key.

    This identifier is not an authentication credential and is never accepted
    from network requests. A private OS file lock prevents concurrent first-run
    callers from observing the identity file between O_EXCL creation and write.
    """
    directory = Path(root).expanduser() if root is not None else data_root()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        try:
            parent_metadata = directory.lstat()
        except OSError as exc:
            raise RuntimeError("Local Yuki owner identity parent is unavailable.") from exc
        if not stat.S_ISDIR(parent_metadata.st_mode):
            raise RuntimeError("Local Yuki owner identity parent must be a real directory.")
        if parent_metadata.st_uid != os.getuid():
            raise RuntimeError("Local Yuki owner identity parent must be owned by the current user.")
        if stat.S_IMODE(parent_metadata.st_mode) & 0o077:
            raise RuntimeError(
                "Local Yuki owner identity parent must not be group/world writable or readable; "
                "restrict the workspace directory to its owner."
            )
    # Windows byte-range locks are process-scoped; this lock also serializes
    # concurrent threads in the same process on every supported platform.
    with _THREAD_LOCK:
        with _exclusive_identity_lock(directory):
            return _load_or_create_locked(directory)
