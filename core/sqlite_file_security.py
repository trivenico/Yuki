"""Private-file preparation for SQLite databases containing personal data.

On POSIX systems the database file is created or tightened to owner-only
permissions. This is defense in depth, not encryption and not protection from
other processes running as the same OS user. On Windows, sensitive SQLite
stores fail closed until protected DACL validation and a lifetime-pinned
SQLite connection factory are available.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat

# Capture support before instrumentation or tests wrap os.open.
_SUPPORTS_DIR_FD_OPEN = os.open in os.supports_dir_fd


class SQLitePathSecurityError(ValueError):
    """The requested SQLite path is unsafe or cannot be secured."""


def _open_posix_parent_directory(parent: Path) -> int:
    """Open and validate the parent once so the database open is race-resistant."""
    required = ("O_DIRECTORY", "O_NOFOLLOW")
    if not all(hasattr(os, flag) for flag in required) or not _SUPPORTS_DIR_FD_OPEN:
        raise SQLitePathSecurityError("secure_directory_relative_open_unavailable")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    flags |= getattr(os, "O_CLOEXEC", 0)
    descriptor = os.open(parent, flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode):
            raise SQLitePathSecurityError("database_parent_must_be_directory")
        if info.st_uid != os.getuid():
            raise SQLitePathSecurityError("database_parent_must_be_owned_by_user")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise SQLitePathSecurityError("database_parent_permissions_not_private")
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def prepare_private_sqlite_path(database_path: str | Path) -> str:
    """Create a private SQLite file relative to a pinned, validated parent."""
    if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
        raise SQLitePathSecurityError("database_path_required")
    requested = Path(database_path).expanduser()
    if requested.name in {"", ".", ".."}:
        raise SQLitePathSecurityError("database_path_invalid")

    # The Windows implementation must validate the protected DACL and keep a
    # no-delete-share guard handle alive for the entire SQLite connection.
    # A pathname-only check followed by a separate SQLite open is vulnerable
    # to ACL and file-substitution races, so do not create or open sensitive
    # stores on Windows until the guarded connection factory is implemented.
    if os.name == "nt":
        raise SQLitePathSecurityError("windows_acl_guarded_sqlite_unavailable")

    parent_descriptor = None
    try:
        parent = requested.parent.resolve()
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = parent / requested.name
        flags = os.O_RDWR | os.O_CREAT
        flags |= getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            parent_descriptor = _open_posix_parent_directory(parent)
            flags |= os.O_NOFOLLOW
            descriptor = os.open(requested.name, flags, 0o600, dir_fd=parent_descriptor)
        else:
            if target.is_symlink():
                raise SQLitePathSecurityError("database_symlink_not_allowed")
            descriptor = os.open(target, flags, 0o600)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise SQLitePathSecurityError("database_must_be_regular_file")
            # st_nlink is available on supported POSIX and Windows runtimes.
            # Reject aliases on every platform; otherwise another path can
            # mutate the same SQLite inode outside this store's path checks.
            if info.st_nlink != 1:
                raise SQLitePathSecurityError("database_hard_links_not_allowed")
            if os.name == "posix":
                if info.st_uid != os.getuid():
                    raise SQLitePathSecurityError("database_must_be_owned_by_user")
                os.fchmod(descriptor, 0o600)
        finally:
            os.close(descriptor)
    except SQLitePathSecurityError:
        raise
    except OSError as exc:
        raise SQLitePathSecurityError("database_path_cannot_be_secured") from exc
    finally:
        if parent_descriptor is not None:
            os.close(parent_descriptor)
    return str(target)
