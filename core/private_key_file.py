"""Secure loading of operator-provisioned private key files."""
from __future__ import annotations

import os
import stat
from pathlib import Path


def load_private_hmac_key(path: str, *, expected_uid: int | None = None) -> bytes:
    """Load a private key through a validated directory chain and pinned FD."""
    if type(path) is not str or not os.path.isabs(path):
        raise ValueError("HMAC key path must be an absolute operator-configured path.")
    if expected_uid is not None and (type(expected_uid) is not int or expected_uid < 0):
        raise ValueError("expected_uid must be a non-negative integer.")
    candidate = Path(path)
    if any(part in {".", ".."} for part in candidate.parts):
        raise ValueError("HMAC key path must not contain dot components.")
    current = Path(candidate.anchor)
    for part in candidate.parts[1:-1]:
        current = current / part
        try:
            info = current.lstat()
        except OSError as exc:
            raise ValueError("HMAC key parent directory is missing or unreadable.") from exc
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, expected_uid if expected_uid is not None else os.getuid()}:
            raise ValueError("HMAC key parent chain contains an untrusted directory.")
        if info.st_mode & 0o022 and not (info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)):
            raise ValueError("HMAC key parent chain contains a writable directory.")
    try:
        before = candidate.lstat()
    except OSError as exc:
        raise ValueError("HMAC key file is missing or unreadable.") from exc
    if not stat.S_ISREG(before.st_mode) or before.st_mode & 0o077 or before.st_nlink != 1:
        raise ValueError("HMAC key must be a private, single-link regular file.")
    if expected_uid is not None and before.st_uid != expected_uid:
        raise ValueError("HMAC key file owner does not match the configured service UID.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or opened.st_mode & 0o077 or opened.st_size < 32 or opened.st_size > 4096):
            raise ValueError("HMAC key file changed or has unsafe metadata while opening.")
        if expected_uid is not None and opened.st_uid != expected_uid:
            raise ValueError("opened HMAC key owner does not match the configured service UID.")
        chunks = bytearray()
        while len(chunks) <= 4096:
            chunk = os.read(fd, min(1024, 4097 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
        key = bytes(chunks).rstrip(bytes((13, 10)))
    finally:
        os.close(fd)
    if len(key) < 32 or len(key) > 4096:
        raise ValueError("HMAC key must contain between 32 and 4096 bytes.")
    return key
