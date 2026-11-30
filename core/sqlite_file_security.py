"""Private-file preparation for SQLite databases containing personal data.

On POSIX systems the database file is created or tightened to owner-only
permissions. This is defense in depth, not encryption and not protection from
other processes running as the same OS user. Windows ACLs remain the
responsibility of the user profile / deployment installer.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat


class SQLitePathSecurityError(ValueError):
    """The requested SQLite path is unsafe or cannot be secured."""


def prepare_private_sqlite_path(database_path: str | Path) -> str:
    """Create the parent and secure a regular, single-link SQLite database file.

    The final path component is opened without following symlinks where the OS
    supports O_NOFOLLOW. Existing hard-linked files are rejected because
    changing permissions on one name would also affect another path.
    """
    if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
        raise SQLitePathSecurityError("database_path_required")

    requested = Path(database_path).expanduser()
    if requested.name in {"", ".", ".."}:
        raise SQLitePathSecurityError("database_path_invalid")

    try:
        parent = requested.parent.resolve()
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = parent / requested.name
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0)
        parent_descriptor = None
        if os.name == "posix":
            # Pin and validate the containing directory before opening the
            # database relative to that directory handle. A writable directory
            # owned by another principal permits database-name substitution
            # even when the final file itself has mode 0600.
            directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            directory_flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            # Walk from the filesystem root with dir_fd-relative opens. This
            # prevents an untrusted ancestor from swapping a path component
            # between validation and opening the final parent directory.
            parent_descriptor = os.open(parent.anchor, directory_flags)
            try:
                for component in parent.parts[1:]:
                    next_descriptor = os.open(
                        component, directory_flags, dir_fd=parent_descriptor,
                    )
                    os.close(parent_descriptor)
                    parent_descriptor = next_descriptor
                    ancestor_info = os.fstat(parent_descriptor)
                    if not stat.S_ISDIR(ancestor_info.st_mode):
                        raise SQLitePathSecurityError("database_parent_directory_unsafe")
                    writable_by_others = bool(ancestor_info.st_mode & 0o022)
                    sticky_root_directory = bool(
                        ancestor_info.st_mode & stat.S_ISVTX
                        and ancestor_info.st_uid == 0
                    )
                    if writable_by_others and not sticky_root_directory:
                        raise SQLitePathSecurityError("database_parent_directory_unsafe")
                parent_info = os.fstat(parent_descriptor)
                if (parent_info.st_uid != os.getuid()
                        or parent_info.st_mode & 0o022):
                    raise SQLitePathSecurityError("database_parent_directory_unsafe")
            except Exception:
                os.close(parent_descriptor)
                parent_descriptor = None
                raise
            flags |= getattr(os, "O_NOFOLLOW", 0)
        elif target.is_symlink():
            raise SQLitePathSecurityError("database_symlink_not_allowed")

        try:
            if parent_descriptor is not None:
                descriptor = os.open(target.name, flags, 0o600, dir_fd=parent_descriptor)
            else:
                descriptor = os.open(target, flags, 0o600)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode):
                    raise SQLitePathSecurityError("database_must_be_regular_file")
                if info.st_nlink != 1:
                    raise SQLitePathSecurityError("database_hard_links_not_allowed")
                if os.name == "posix":
                    os.fchmod(descriptor, 0o600)
            finally:
                os.close(descriptor)
        finally:
            if parent_descriptor is not None:
                os.close(parent_descriptor)
    except SQLitePathSecurityError:
        raise
    except OSError as exc:
        raise SQLitePathSecurityError("database_path_cannot_be_secured") from exc

    return str(target)
