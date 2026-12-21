"""Stable, private owner identity for the local-only CLI conversation store."""
from __future__ import annotations

import os
import re
import secrets
import stat
from pathlib import Path

from core.portable_paths import data_root

_OWNER_ID = re.compile(r"^local-[A-Za-z0-9_-]{24,64}$")
_FILENAME = "local-owner-id"


def _read_owner_id(path: Path) -> str:
    """Read and validate a published owner identity without following symlinks."""
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise RuntimeError("Local Yuki owner identity must be a regular file.")
        if os.name == "posix":
            if metadata.st_uid != os.getuid():
                raise RuntimeError("Local Yuki owner identity must be owned by the current user.")
            if metadata.st_nlink != 1:
                raise RuntimeError("Local Yuki owner identity must not have hard links.")
            if metadata.st_mode & 0o077:
                raise RuntimeError("Local Yuki owner identity permissions are too broad; restrict the file to its owner.")
        with os.fdopen(fd, "r", encoding="ascii") as stream:
            fd = -1
            value = stream.read(257)
            if len(value) > 256:
                raise RuntimeError("Local Yuki owner identity file is oversized.")
            value = value.strip()
    finally:
        if fd >= 0:
            os.close(fd)
    if not _OWNER_ID.fullmatch(value):
        raise RuntimeError("Local Yuki owner identity file is invalid; do not delete it unless you intend to orphan local conversations.")
    return value


def load_or_create_local_owner_id(root: str | Path | None = None) -> str:
    """Load or atomically publish a private, non-secret local ownership key.

    The temporary file is fully written and fsynced before a same-filesystem
    hard link publishes it under the canonical name. Link creation is atomic
    and does not replace an existing identity, so concurrent first-run
    processes can never observe a partially written owner ID.
    """
    directory = Path(root).expanduser() if root is not None else data_root()
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        directory_info = directory.stat(follow_symlinks=False)
        if not stat.S_ISDIR(directory_info.st_mode):
            raise RuntimeError("Local Yuki owner identity parent must be a directory.")
        if directory_info.st_uid != os.getuid():
            raise RuntimeError("Local Yuki owner identity parent must be owned by the current user.")
        if directory_info.st_mode & 0o022:
            raise RuntimeError("Local Yuki owner identity parent directory must not be group/world writable.")
    path = directory / _FILENAME

    try:
        return _read_owner_id(path)
    except FileNotFoundError:
        pass

    value = "local-" + secrets.token_urlsafe(32)
    temporary = directory / (".local-owner-id-" + secrets.token_hex(16))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(value + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # os.link publishes only if the destination does not already exist.
            # Unlike writing directly to an O_EXCL-created destination, readers
            # can never open the canonical path before its contents are complete.
            os.link(temporary, path)
        except FileExistsError:
            return _read_owner_id(path)
        return value
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
