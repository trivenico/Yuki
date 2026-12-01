"""Portable authenticated encrypted backups for Yuki desktop data.

Backups use a user-supplied passphrase (scrypt + AES-256-GCM). An opt-in
portable-memory option embeds the profile key only inside the encrypted archive;
it is never staged as a plaintext file. The source is never modified. The first implementation is deliberately bounded to 512 MiB
of uncompressed backup data to keep memory use predictable.
"""
from __future__ import annotations

import base64
import ctypes
import errno
import hashlib
import hmac
import json
import os
import shutil
import stat
import sqlite3
import tarfile
import tempfile
import unicodedata
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Mapping

MAGIC = b"YUKIBK1\0"
SALT_BYTES = 16
NONCE_BYTES = 12
MAX_BACKUP_BYTES = 512 * 1024 * 1024
MAX_FILES = 10_000
SQLITE_SUFFIXES = {".sqlite", ".sqlite3", ".db"}
NATIVE_ROOT_BACKUP_FILES = frozenset({"yuki_memory.json", "yuki_tasks.json", "yuki_learning.json", "yuki_audit.json"})


class BackupError(RuntimeError):
    """Raised when a backup cannot be safely created or restored."""


class _RestoreTemporaryDirectory(tempfile.TemporaryDirectory):
    """Report cleanup failures without hiding whether restore publication occurred."""

    def __init__(self, *args, publication_state, **kwargs):
        super().__init__(*args, **kwargs)
        self._publication_state = publication_state

    def __exit__(self, exc_type, exc, traceback):
        try:
            return super().__exit__(exc_type, exc, traceback)
        except Exception as cleanup_error:
            if self._publication_state["published"] and exc is not None:
                raise BackupError(
                    "Restore was published, but post-publication durability confirmation and "
                    "temporary staging cleanup both failed; durability is unconfirmed. "
                    "Verify the destination "
                    "and inspect the private staging directory before retrying."
                ) from cleanup_error
            if self._publication_state["published"]:
                raise BackupError(
                    "Restore was published, but temporary staging cleanup failed; "
                    "verify the destination before retrying."
                ) from cleanup_error
            if exc is not None:
                raise BackupError(
                    "Restore failed and temporary staging cleanup also failed; "
                    "inspect the private staging directory before retrying."
                ) from cleanup_error
            raise BackupError(
                "Restore staging cleanup failed; inspect the private staging "
                "directory before retrying."
            ) from cleanup_error


def _fsync_directory(path: Path) -> None:
    """Persist directory-entry changes where directory descriptors are supported."""
    if os.name != "posix":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_staged_tree(root: Path) -> None:
    """Flush staged regular files and directories before atomic publication.

    POSIX filesystems that honor fsync can then persist both file contents and
    the directory entries that make up the staged tree. Other platforms retain
    their native durability behavior.
    """
    if os.name != "posix":
        return
    for current, _dirs, files in os.walk(root, topdown=False, followlinks=False):
        directory = Path(current)
        for name in files:
            path = directory / name
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(path, flags)
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    raise OSError("staged entry is not a regular file")
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        descriptor = os.open(directory, flags)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)



def _open_directory_nofollow(path: Path) -> int:
    """Pin a directory by walking every absolute path component without following symlinks."""
    candidate = Path(os.path.abspath(path))
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise BackupError("Race-resistant directory publication is unsupported on this platform.")
    descriptor = os.open(candidate.parts[0], os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in candidate.parts[1:]:
            next_descriptor = os.open(
                component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=descriptor,
            )
            os.close(descriptor)
            descriptor = next_descriptor
        return descriptor
    except OSError as exc:
        os.close(descriptor)
        raise BackupError("Restore publication directory changed or contains a symbolic link.") from exc


def _rename_directory_noreplace(source: Path, destination: Path) -> None:
    """Atomically publish a directory without following mutable parent pathnames."""
    if os.name == "nt":
        try:
            os.rename(source, destination)
            return
        except FileExistsError as exc:
            raise BackupError("Restore destination appeared during publication; refusing to overwrite it.") from exc
        except OSError as exc:
            if getattr(exc, "winerror", None) in {80, 183}:
                raise BackupError("Restore destination appeared during publication; refusing to overwrite it.") from exc
            raise

    if os.name != "posix":
        raise BackupError("Atomic no-replace directory publication is unsupported on this platform.")

    source_fd = _open_directory_nofollow(source.parent)
    destination_fd = None
    try:
        destination_fd = _open_directory_nofollow(destination.parent)
        platform_name = os.uname().sysname
        libc = ctypes.CDLL(None, use_errno=True)
        if platform_name == "Linux":
            rename = libc.renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            rename.restype = ctypes.c_int
            result = rename(source_fd, os.fsencode(source.name), destination_fd, os.fsencode(destination.name), 1)
        elif platform_name == "Darwin":
            rename = libc.renameatx_np
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            rename.restype = ctypes.c_int
            result = rename(source_fd, os.fsencode(source.name), destination_fd, os.fsencode(destination.name), 0x00000004)
        else:
            raise BackupError("Atomic no-replace directory publication is unsupported on this platform.")
        if result == 0:
            return
        error = ctypes.get_errno()
        if error == errno.EEXIST:
            raise BackupError("Restore destination appeared during publication; refusing to overwrite it.")
        if error in {errno.ENOSYS, errno.EINVAL, getattr(errno, "EOPNOTSUPP", errno.EINVAL)}:
            raise BackupError("Atomic no-replace directory publication is unsupported by this filesystem.")
        raise OSError(error, os.strerror(error), os.fspath(destination))
    except AttributeError as exc:
        raise BackupError("Atomic no-replace directory publication is unavailable on this system.") from exc
    finally:
        os.close(source_fd)
        if destination_fd is not None:
            os.close(destination_fd)


def _reject_symlink_path_components(path: Path, *, label: str) -> Path:
    """Return an absolute lexical path after rejecting symlinks in every component."""
    candidate = Path(os.path.abspath(os.fspath(path.expanduser())))
    current = Path(candidate.anchor)
    for component in candidate.parts[1:]:
        current = current / component
        try:
            info = current.lstat()
        except FileNotFoundError:
            # Remaining components cannot exist if this one is absent.
            break
        except OSError as exc:
            raise BackupError(f"{label} path could not be inspected safely.") from exc
        if stat.S_ISLNK(info.st_mode):
            raise BackupError(f"{label} path must not traverse symbolic links.")
    return candidate


def _crypto():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ImportError as exc:
        raise BackupError(
            "Encrypted backups require cryptography; install requirements-memory-security.txt."
        ) from exc
    return AESGCM, Scrypt


def _derive_memory_wrap_key(backup_key: bytes, salt: bytes) -> bytes:
    """Derive a domain-separated AES key for the portable memory DEK envelope."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=b"yuki-memory-key-wrap:v1",
    ).derive(backup_key)


def _derive(passphrase: str, salt: bytes, Scrypt):
    if not isinstance(passphrase, str) or len(passphrase) < 12 or len(passphrase) > 1024:
        raise BackupError("Backup passphrase must contain 12-1024 characters.")
    try:
        return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase.encode("utf-8"))
    except Exception as exc:
        raise BackupError("Could not derive the backup encryption key.") from exc


def _inventory(root: Path, identities: dict[Path, tuple] | None = None) -> list[Path]:
    if root.is_symlink():
        raise BackupError("Backup source must not be a symbolic link.")
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise BackupError("Backup source must be a directory.")
    files = []
    portable_paths = set()
    for current, dirs, names in os.walk(root, followlinks=False):
        base = Path(current)
        for name in dirs:
            if (base / name).is_symlink():
                raise BackupError("Backup source contains a symbolic link.")
        for name in names:
            item = base / name
            try:
                info = item.lstat()
            except OSError as exc:
                raise BackupError("Backup source changed during inventory.") from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise BackupError("Backup source contains an unsupported or hard-linked file.")
            relative = PurePosixPath(item.relative_to(root).as_posix())
            try:
                validated = _safe_archive_path(relative.as_posix())
            except BackupError:
                raise
            portable_key = _portable_archive_key(validated)
            if portable_key in portable_paths:
                raise BackupError("Backup source contains paths that collide on a supported operating system.")
            portable_paths.add(portable_key)
            if relative.as_posix().casefold() == "yuki_backup_manifest.json":
                raise BackupError("Source contains the reserved backup manifest filename.")
            if identities is not None:
                identities[item] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            files.append(item)
    database_paths = {
        item for item in files if item.suffix.lower() in SQLITE_SUFFIXES
    }
    database_names = {item.as_posix() for item in database_paths}
    sqlite_sidecars = {
        Path(str(database) + suffix)
        for database in database_paths
        for suffix in ("-wal", "-shm", "-journal")
    }
    # Sidecars only have meaning alongside their database. An orphan WAL or
    # rollback journal may be evidence of interrupted storage activity; never
    # archive it as an ordinary file and later restore it without its database.
    for item in files:
        if item.name.endswith(("-wal", "-shm", "-journal")):
            base = item.as_posix()
            suffix = next(s for s in ("-wal", "-shm", "-journal") if base.endswith(s))
            if base[:-len(suffix)] not in database_names:
                raise BackupError("Backup source contains an orphan SQLite sidecar.")
    files = [item for item in files if item not in sqlite_sidecars]
    if len(files) > MAX_FILES:
        raise BackupError("Backup contains too many files.")
    return sorted(files, key=lambda p: p.relative_to(root).as_posix())


_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
    *(f"COM{i}" for i in ("¹", "²", "³")),
    *(f"LPT{i}" for i in ("¹", "²", "³")),
}
_WINDOWS_FORBIDDEN = set('<>:"\\\\|?*')


def _portable_archive_key(path: PurePosixPath) -> tuple[str, ...]:
    """Normalize a validated path for case-insensitive Windows collision checks."""
    return tuple(unicodedata.normalize("NFKC", part).casefold() for part in path.parts)


def _safe_archive_path(raw_name: str) -> PurePosixPath:
    if not isinstance(raw_name, str) or not raw_name or "\\x00" in raw_name:
        raise BackupError("Backup contains an unsafe cross-platform path.")
    # Validate raw segments before PurePosixPath normalizes away dot segments.
    if raw_name.startswith("/") or "\\\\" in raw_name:
        raise BackupError("Backup contains an unsafe cross-platform path.")
    segments = raw_name.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise BackupError("Backup contains an unsafe path.")
    for segment in segments:
        if (
            segment.endswith((".", " "))
            or any(ord(char) < 32 or char in _WINDOWS_FORBIDDEN for char in segment)
        ):
            raise BackupError("Backup contains a path that is not portable across operating systems.")
        device_stem = segment.split(".", 1)[0].upper()
        if device_stem in _WINDOWS_RESERVED_NAMES:
            raise BackupError("Backup contains a reserved Windows device path.")
    return PurePosixPath(*segments)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()



def _sqlite_source_identity(path: Path):
    """Open and identify a SQLite source without following path symlinks."""
    candidate = Path(os.path.abspath(path))
    directory_fds = []
    descriptor = None
    try:
        if os.name == "posix" and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
            current_fd = os.open(candidate.parts[0], os.O_RDONLY | os.O_DIRECTORY)
            directory_fds.append(current_fd)
            for component in candidate.parts[1:-1]:
                current_fd = os.open(
                    component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                    dir_fd=current_fd,
                )
                directory_fds.append(current_fd)
            before = os.stat(candidate.parts[-1], dir_fd=current_fd, follow_symlinks=False)
            descriptor = os.open(
                candidate.parts[-1], os.O_RDONLY | os.O_NOFOLLOW,
                dir_fd=current_fd,
            )
        else:
            _reject_symlink_path_components(candidate, label="SQLite backup source")
            before = candidate.lstat()
            descriptor = os.open(candidate, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        opened = os.fstat(descriptor)
        identity = (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
        before_identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or identity != before_identity:
            raise BackupError("SQLite backup source changed or is not a single-link regular file.")
        return descriptor, identity
    except BackupError:
        if descriptor is not None:
            os.close(descriptor)
        for fd in reversed(directory_fds):
            os.close(fd)
        raise
    except OSError as exc:
        if descriptor is not None:
            os.close(descriptor)
        for fd in reversed(directory_fds):
            os.close(fd)
        raise BackupError("SQLite backup source could not be opened safely.") from exc


def _verify_sqlite_source_identity(path: Path, descriptor: int, expected) -> None:
    try:
        opened = os.fstat(descriptor)
        current = path.lstat()
    except OSError as exc:
        raise BackupError("SQLite backup source changed during snapshot creation.") from exc
    opened_identity = (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
    current_identity = (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns)
    if not stat.S_ISREG(current.st_mode) or opened_identity != expected or current_identity != expected:
        raise BackupError("SQLite backup source changed during snapshot creation.")


def _snapshot_sqlite_source(path: Path, expected_identity=None) -> bytes:
    """Snapshot SQLite and ensure its inode still matches the inventory record."""
    descriptor, identity = _sqlite_source_identity(path)
    if expected_identity is not None and identity != expected_identity:
        os.close(descriptor)
        raise BackupError("SQLite backup source changed after inventory.")
    source_db = None
    try:
        _verify_sqlite_source_identity(path, descriptor, identity)
        source_db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        _verify_sqlite_source_identity(path, descriptor, identity)
        with tempfile.TemporaryDirectory() as snapshot_dir:
            snapshot_path = Path(snapshot_dir) / "snapshot.sqlite3"
            target_db = sqlite3.connect(snapshot_path)
            try:
                source_db.backup(target_db)
                check = target_db.execute("PRAGMA integrity_check").fetchone()
                if not check or check[0] != "ok":
                    raise BackupError("SQLite integrity check failed during backup.")
                target_db.commit()
            finally:
                target_db.close()
            _verify_sqlite_source_identity(path, descriptor, identity)
            return snapshot_path.read_bytes()
    except sqlite3.Error as exc:
        raise BackupError("SQLite source could not be snapshotted safely.") from exc
    finally:
        if source_db is not None:
            source_db.close()
        os.close(descriptor)



def _read_backup_source_file(path: Path, expected_identity=None) -> bytes:
    """Read a regular source and bind it to the identity recorded at inventory."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    candidate = Path(os.path.abspath(candidate))
    directory_fds = []
    descriptor = None
    try:
        if os.name == "posix" and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
            current_fd = os.open(candidate.parts[0], os.O_RDONLY | os.O_DIRECTORY)
            directory_fds.append(current_fd)
            for component in candidate.parts[1:-1]:
                current_fd = os.open(
                    component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                    dir_fd=current_fd,
                )
                directory_fds.append(current_fd)
            before = os.stat(candidate.parts[-1], dir_fd=current_fd, follow_symlinks=False)
            descriptor = os.open(
                candidate.parts[-1], os.O_RDONLY | getattr(os, "O_BINARY", 0) | os.O_NOFOLLOW,
                dir_fd=current_fd,
            )
        else:
            _reject_symlink_path_components(candidate, label="Backup source file")
            before = candidate.lstat()
            descriptor = os.open(candidate, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        opened = os.fstat(descriptor)
        identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or identity(before) != identity(opened)
            or (expected_identity is not None and identity(opened) != expected_identity)
        ):
            raise BackupError("Backup source file changed after inventory or is not a single-link regular file.")
        if opened.st_size < 0 or opened.st_size > MAX_BACKUP_BYTES:
            raise BackupError("Backup source file exceeds the supported size limit.")
        chunks = []
        remaining = MAX_BACKUP_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
        if identity(opened) != identity(after) or len(payload) != opened.st_size:
            raise BackupError("Backup source file changed while it was being read.")
        if len(payload) > MAX_BACKUP_BYTES:
            raise BackupError("Backup source file exceeds the supported size limit.")
        return payload
    except BackupError:
        raise
    except OSError as exc:
        raise BackupError("Backup source file could not be opened safely.") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        for directory_fd in reversed(directory_fds):
            os.close(directory_fd)


def _read_additional_backup_file(path: Path) -> bytes:
    """Read one allowlisted source without following any path-component symlink."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    candidate = Path(os.path.abspath(candidate))
    parts = candidate.parts
    if not parts:
        raise BackupError("Additional backup source must be a private regular file.")

    directory_fds = []
    descriptor = None
    try:
        if os.name == "posix" and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
            # Walk from the filesystem root using directory descriptors. O_NOFOLLOW
            # applies to every component, closing the parent-directory symlink gap
            # that remains when only the final file is opened with O_NOFOLLOW.
            current_fd = os.open(parts[0], os.O_RDONLY | os.O_DIRECTORY)
            directory_fds.append(current_fd)
            for component in parts[1:-1]:
                current_fd = os.open(
                    component,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                    dir_fd=current_fd,
                )
                directory_fds.append(current_fd)
            before = os.stat(parts[-1], dir_fd=current_fd, follow_symlinks=False)
            if stat.S_ISLNK(before.st_mode):
                raise BackupError("Additional backup source must be a private regular file.")
            descriptor = os.open(
                parts[-1],
                os.O_RDONLY | getattr(os, "O_BINARY", 0) | os.O_NOFOLLOW,
                dir_fd=current_fd,
            )
        else:
            # On platforms without dir_fd/O_NOFOLLOW support, retain the
            # conservative final-component checks and verify the resolved path.
            before = candidate.lstat()
            if stat.S_ISLNK(before.st_mode):
                raise BackupError("Additional backup source must be a private regular file.")
            resolved = candidate.resolve(strict=True)
            if resolved != candidate:
                raise BackupError("Additional backup source path must not traverse symbolic links.")
            descriptor = os.open(candidate, os.O_RDONLY | getattr(os, "O_BINARY", 0))

        opened = os.fstat(descriptor)
        identity_before = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        identity_opened = (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
        if identity_before != identity_opened:
            raise BackupError("Additional backup source changed while it was being opened.")
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise BackupError("Additional backup source must be a private regular file.")
        if os.name == "posix" and (
            opened.st_uid != os.geteuid() or stat.S_IMODE(opened.st_mode) & 0o077
        ):
            raise BackupError("Additional backup source must be owned by the current user and private.")
        if opened.st_size < 0 or opened.st_size > MAX_BACKUP_BYTES:
            raise BackupError("An additional backup file exceeds the backup size limit.")
        chunks = []
        remaining = MAX_BACKUP_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        after = os.fstat(descriptor)
        identity_after = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
        if identity_opened != identity_after or len(payload) != opened.st_size:
            raise BackupError("Additional backup source changed while it was being read.")
        if len(payload) > MAX_BACKUP_BYTES:
            raise BackupError("An additional backup file exceeds the backup size limit.")
        return payload
    except BackupError:
        raise
    except OSError as exc:
        raise BackupError("An additional backup file could not be opened safely.") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
        for directory_fd in reversed(directory_fds):
            os.close(directory_fd)


def create_encrypted_backup(
    source: Path, destination: Path, passphrase: str, *,
    additional_files: Mapping[str, Path] | None = None,
    additional_roots: Mapping[str, Path] | None = None,
    memory_key_export: bytes | None = None,
) -> dict:
    AESGCM, Scrypt = _crypto()
    src = _reject_symlink_path_components(source, label="Backup source")
    dst = _reject_symlink_path_components(destination, label="Backup destination")
    root = src.resolve(strict=True)
    output = dst.resolve()
    if root == output or root in output.parents:
        raise BackupError("Backup output must be outside the source data directory.")
    source_identities: dict[Path, tuple] = {}
    files = _inventory(root, source_identities)
    # The backup is a restorable Yuki_HOME package: desktop state lives in .yuki/ and the configured workspace is a sibling directory.
    archive_items = [('.yuki/' + p.relative_to(root).as_posix(), p) for p in files]
    used_paths = {_portable_archive_key(_safe_archive_path(rel)) for rel, _ in archive_items}
    for prefix, additional_root in (additional_roots or {}).items():
        safe_prefix = _safe_archive_path(prefix)
        if safe_prefix.as_posix() != "workspace":
            raise BackupError("Additional backup directories must be placed under workspace/.")
        extra_root = Path(additional_root).expanduser()
        extra_root = _reject_symlink_path_components(
            extra_root, label="Additional backup directory",
        )
        try:
            extra_root = extra_root.resolve(strict=True)
        except OSError as exc:
            raise BackupError("An additional backup directory is unavailable.") from exc
        if extra_root == root or extra_root in root.parents or root in extra_root.parents:
            raise BackupError("Additional backup directories must be separate from the desktop profile.")
        if extra_root == output or extra_root in output.parents:
            raise BackupError("Backup output must be outside every source data directory.")
        extra_identities: dict[Path, tuple] = {}
        for extra_file in _inventory(extra_root, extra_identities):
            source_identities[extra_file] = extra_identities[extra_file]
            relative = (safe_prefix / extra_file.relative_to(extra_root)).as_posix()
            portable_key = _portable_archive_key(_safe_archive_path(relative))
            if portable_key in used_paths:
                raise BackupError("Additional backup directory collides with an existing archive path.")
            used_paths.add(portable_key)
            archive_items.append((relative, extra_file))
    for relative, external_path in (additional_files or {}).items():
        safe_relative = _safe_archive_path(relative)
        if safe_relative.as_posix().casefold() == "yuki_backup_manifest.json":
            raise BackupError("Additional backup file cannot shadow the reserved backup manifest.")
        if not (safe_relative.as_posix().startswith((".yuki/", "workspace/")) or (len(safe_relative.parts) == 1 and safe_relative.name in NATIVE_ROOT_BACKUP_FILES)):
            raise BackupError("Additional backup files must use an approved Yuki profile or native root path.")
        portable_key = _portable_archive_key(safe_relative)
        if portable_key in used_paths:
            raise BackupError("Additional backup file collides with an existing archive path.")
        used_paths.add(portable_key)
        item = Path(external_path).expanduser()
        archive_items.append((safe_relative.as_posix(), _read_additional_backup_file(item)))
    salt = os.urandom(SALT_BYTES)
    nonce = os.urandom(NONCE_BYTES)
    key = _derive(passphrase, salt, Scrypt)
    if memory_key_export is not None:
        if not isinstance(memory_key_export, bytes) or not 1 <= len(memory_key_export) <= 2048:
            raise BackupError("Portable memory key export is invalid.")
        try:
            key_metadata = json.loads(memory_key_export.decode("utf-8"))
            if (
                not isinstance(key_metadata, dict)
                or set(key_metadata) != {"schema_version", "profile_id", "key"}
                or key_metadata.get("schema_version") != 1
                or not isinstance(key_metadata.get("profile_id"), str)
                or not isinstance(key_metadata.get("key"), str)
                or len(base64.b64decode(key_metadata["key"], validate=True)) != 32
            ):
                raise ValueError("invalid key metadata")
            from core.profile_identity import profile_memory_keyring_account
            profile_id = key_metadata["profile_id"]
            profile_memory_keyring_account(profile_id)
            identity = json.loads((root / "profile_identity.json").read_text(encoding="utf-8"))
            if identity.get("schema_version") != 1 or identity.get("profile_id") != profile_id:
                raise ValueError("profile identity mismatch")
            memory_nonce = os.urandom(NONCE_BYTES)
            memory_aad = b"yuki-memory-key-export:v1:" + profile_id.encode("ascii")
            wrapped_key = AESGCM(_derive_memory_wrap_key(key, salt)).encrypt(
                memory_nonce, memory_key_export, memory_aad,
            )
            memory_key_export = json.dumps({
                "schema_version": 1,
                "profile_id": profile_id,
                "nonce": base64.b64encode(memory_nonce).decode("ascii"),
                "ciphertext": base64.b64encode(wrapped_key).decode("ascii"),
            }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        except Exception as exc:
            raise BackupError("Portable memory key export does not match the source profile.") from exc
        secret_path = ".yuki/memory_key_export.json"
        secret_key = _portable_archive_key(_safe_archive_path(secret_path))
        if secret_key in used_paths:
            raise BackupError("Portable memory key export collides with profile data.")
        used_paths.add(secret_key)
        archive_items.append((secret_path, memory_key_export))
    if len(archive_items) > MAX_FILES:
        raise BackupError("Backup contains too many files.")
    total = sum(len(item) if isinstance(item, bytes) else item.stat().st_size for _, item in archive_items)
    if total > MAX_BACKUP_BYTES:
        raise BackupError("Backup exceeds the 512 MiB uncompressed size limit.")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise BackupError("Backup output already exists; refusing to overwrite it.")

    manifest_files = []
    with tempfile.TemporaryFile() as archive_file:
        with tarfile.open(fileobj=archive_file, mode="w:") as archive:
            for rel, item in archive_items:
                if isinstance(item, bytes):
                    payload = item
                elif item.suffix.lower() in SQLITE_SUFFIXES:
                    payload = _snapshot_sqlite_source(item, source_identities.get(item))
                elif not isinstance(item, bytes):
                    payload = _read_backup_source_file(item, source_identities.get(item))
                if rel.casefold() == "yuki_backup_manifest.json":
                    raise BackupError("Source contains a reserved backup manifest filename.")
                if rel.casefold() == ".yuki/memory_key_export.json" and memory_key_export is None:
                    raise BackupError("Source contains a reserved portable memory key export filename.")
                digest = hashlib.sha256(payload).hexdigest()
                manifest_files.append({"path": rel, "size": len(payload), "sha256": digest})
                info = tarfile.TarInfo(name=rel)
                info.size = len(payload)
                info.mode = 0o600
                archive.addfile(info, BytesIO(payload))
                if archive_file.tell() > MAX_BACKUP_BYTES:
                    raise BackupError("Backup archive exceeds the 512 MiB limit.")
            metadata = json.dumps(
                {"schema_version": 3, "product": "Yuki Desktop", "layout": "yuki-home", "files": manifest_files},
                sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")
            info = tarfile.TarInfo(name="YUKI_BACKUP_MANIFEST.json")
            info.size = len(metadata)
            info.mode = 0o600
            archive.addfile(info, BytesIO(metadata))
        archive_file.seek(0)
        plaintext = archive_file.read(MAX_BACKUP_BYTES + 1)
    if len(plaintext) > MAX_BACKUP_BYTES:
        raise BackupError("Backup archive exceeds the 512 MiB limit.")
    encrypted = AESGCM(key).encrypt(nonce, plaintext, MAGIC)
    fd, temporary = tempfile.mkstemp(prefix=".yuki-backup-", dir=str(output.parent))
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(MAGIC + salt + nonce + encrypted)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # Hard-link publication is atomic and fails if another process created the target.
            os.link(temporary, output)
            try:
                _fsync_directory(output.parent)
            except OSError as exc:
                raise BackupError("Backup was published, but filesystem durability could not be confirmed; verify the file before retrying.") from exc
        except FileExistsError as exc:
            raise BackupError("Backup output appeared during creation; refusing to overwrite it.") from exc
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return {
        "path": str(output),
        "file_count": len(manifest_files),
        "size_bytes": output.stat().st_size,
        "memory_key_included": memory_key_export is not None,
    }


def _read_backup_bounded(path: Path) -> bytes:
    """Read a regular, single-link backup without following a symlink or trusting its size."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise BackupError("Backup file could not be opened safely.") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BackupError("Backup must be a regular file with no hard links.")
        if info.st_size <= 0 or info.st_size > MAX_BACKUP_BYTES + len(MAGIC) + SALT_BYTES + NONCE_BYTES + 16:
            raise BackupError("Encrypted backup exceeds the supported size limit.")
        chunks = []
        remaining = MAX_BACKUP_BYTES + len(MAGIC) + SALT_BYTES + NONCE_BYTES + 17
        while remaining:
            chunk = os.read(descriptor, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > MAX_BACKUP_BYTES + len(MAGIC) + SALT_BYTES + NONCE_BYTES + 16:
            raise BackupError("Encrypted backup exceeds the supported size limit.")
        return raw
    finally:
        os.close(descriptor)


def restore_encrypted_backup(
    backup: Path, destination: Path, passphrase: str, *,
    keyring_module=None, import_memory_key: bool = False,
) -> dict:
    AESGCM, Scrypt = _crypto()
    backup_path = _reject_symlink_path_components(backup, label="Backup input")
    target_path = _reject_symlink_path_components(destination, label="Restore destination")
    if not backup_path.is_file():
        raise BackupError("Backup file does not exist.")
    raw = _read_backup_bounded(backup_path)
    header_size = len(MAGIC) + SALT_BYTES + NONCE_BYTES
    if len(raw) <= header_size + 16 or not raw.startswith(MAGIC):
        raise BackupError("Backup format is invalid.")
    if len(raw) > MAX_BACKUP_BYTES + header_size + 16:
        raise BackupError("Encrypted backup exceeds the supported size limit.")
    offset = len(MAGIC)
    salt = raw[offset:offset + SALT_BYTES]
    nonce = raw[offset + SALT_BYTES:header_size]
    key = _derive(passphrase, salt, Scrypt)
    try:
        plaintext = AESGCM(key).decrypt(nonce, raw[header_size:], MAGIC)
    except Exception as exc:
        raise BackupError("Backup authentication failed; passphrase may be wrong or file altered.") from exc

    target = target_path.resolve()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise BackupError("Restore destination must be empty; no existing data will be overwritten.")
    target.parent.mkdir(parents=True, exist_ok=True)
    publication_state = {"published": False}
    with _RestoreTemporaryDirectory(
        prefix=".yuki-restore-", dir=str(target.parent),
        publication_state=publication_state,
    ) as tmp:
        stage = Path(tmp) / "data"
        stage.mkdir(mode=0o700)
        manifest = None
        memory_key_export = None
        seen = set()
        seen_portable = set()
        total = 0
        try:
            with tarfile.open(fileobj=BytesIO(plaintext), mode="r:") as archive:
                members = archive.getmembers()
                if len(members) > MAX_FILES + 1:
                    raise BackupError("Backup contains too many archive entries.")
                for member in members:
                    if isinstance(member.size, bool) or not isinstance(member.size, int) or member.size < 0 or member.size > MAX_BACKUP_BYTES:
                        raise BackupError("Backup archive contains an invalid or oversized member.")
                    name = _safe_archive_path(member.name)
                    portable_name = _portable_archive_key(name)
                    if member.name in seen or portable_name in seen_portable:
                        raise BackupError("Backup contains duplicate or cross-platform-colliding paths.")
                    seen.add(member.name)
                    seen_portable.add(portable_name)
                    if member.name == "YUKI_BACKUP_MANIFEST.json":
                        if not member.isfile() or member.size > 2 * 1024 * 1024:
                            raise BackupError("Backup manifest is not a bounded regular file.")
                        stream = archive.extractfile(member)
                        if stream is None:
                            raise BackupError("Backup manifest could not be read.")
                        metadata = stream.read(2 * 1024 * 1024 + 1)
                        if len(metadata) != member.size or len(metadata) > 2 * 1024 * 1024:
                            raise BackupError("Backup manifest exceeds the metadata size limit.")
                        manifest = json.loads(metadata.decode("utf-8"))
                        continue
                    if member.name.casefold() == "yuki_backup_manifest.json":
                        raise BackupError("Backup contains a non-canonical reserved manifest path.")
                    if _portable_archive_key(name) == (".yuki", "memory_key_export.json"):
                        if member.name != ".yuki/memory_key_export.json":
                            raise BackupError("Portable memory key export path is not canonical.")
                        if not member.isfile() or member.size > 2048:
                            raise BackupError("Portable memory key export is invalid.")
                        memory_key_export = archive.extractfile(member).read(2049)
                        if len(memory_key_export) != member.size or len(memory_key_export) > 2048:
                            raise BackupError("Portable memory key export is invalid.")
                        total += member.size
                        if total > MAX_BACKUP_BYTES:
                            raise BackupError("Restored data exceeds the supported size limit.")
                        continue
                    if not member.isfile():
                        raise BackupError("Backup contains a non-regular file.")
                    total += member.size
                    if total > MAX_BACKUP_BYTES:
                        raise BackupError("Restored data exceeds the supported size limit.")
                    out = stage.joinpath(*name.parts)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    if stage.resolve() not in out.resolve().parents:
                        raise BackupError("Backup path escapes the restore directory.")
                    source_stream = archive.extractfile(member)
                    with out.open("xb") as destination_stream:
                        shutil.copyfileobj(source_stream, destination_stream, length=1024 * 1024)
            if (
                not isinstance(manifest, dict)
                or isinstance(manifest.get("schema_version"), bool)
                or not isinstance(manifest.get("schema_version"), int)
                or manifest.get("schema_version") not in {1, 2, 3}
            ):
                raise BackupError("Backup manifest is missing or unsupported.")
            schema_version = manifest["schema_version"]
            if schema_version in {2, 3} and manifest.get("layout") != "yuki-home":
                raise BackupError("Backup profile layout is unsupported.")
            entries = manifest.get("files")
            if not isinstance(entries, list) or len(entries) > MAX_FILES:
                raise BackupError("Backup manifest file inventory is invalid.")
            expected = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    raise BackupError("Backup manifest entry is invalid.")
                rel = entry.get("path")
                digest = entry.get("sha256")
                size = entry.get("size")
                if (
                    not isinstance(rel, str)
                    or not rel
                    or not isinstance(digest, str)
                    or len(digest) != 64
                    or any(ch not in "0123456789abcdef" for ch in digest)
                    or isinstance(size, bool)
                    or not isinstance(size, int)
                    or size < 0
                    or size > MAX_BACKUP_BYTES
                    or rel in expected
                ):
                    raise BackupError("Backup manifest entry is invalid or duplicated.")
                try:
                    rel = _safe_archive_path(rel).as_posix()
                except BackupError as exc:
                    raise BackupError("Backup manifest contains an unsafe path.") from exc
                if schema_version == 2 and not rel.startswith((".yuki/", "workspace/")):
                    raise BackupError("Backup manifest contains a path outside the Yuki profile package.")
                if schema_version == 3 and not (rel.startswith((".yuki/", "workspace/")) or (len(_safe_archive_path(rel).parts) == 1 and rel in NATIVE_ROOT_BACKUP_FILES)):
                    raise BackupError("Backup manifest contains a path outside the approved Yuki profile package.")
                expected_path = rel
                if schema_version == 1 and not rel.startswith(("workspace/", ".yuki/")):
                    expected_path = ".yuki/" + rel
                if expected_path in expected:
                    raise BackupError("Backup manifest paths collide after profile normalization.")
                expected[expected_path] = entry
            # Version 1 archives stored desktop files at archive root and the
            # workspace as a sibling. Normalize them to the current YUKI_HOME
            # package layout without changing their authenticated file payloads.
            if schema_version == 1:
                desktop_root = stage / ".yuki"
                desktop_root.mkdir(mode=0o700, exist_ok=True)
                for child in tuple(stage.iterdir()):
                    if child.name in {"workspace", ".yuki"}:
                        continue
                    child.rename(desktop_root / child.name)
            if schema_version in {2, 3}:
                (stage / ".yuki").mkdir(mode=0o700, exist_ok=True)
            actual = {p.relative_to(stage).as_posix(): p for p in stage.rglob("*") if p.is_file()}
            secret_entry = expected.pop(".yuki/memory_key_export.json", None)
            if secret_entry is not None and memory_key_export is None:
                raise BackupError("Portable memory key export is missing from the authenticated archive.")
            if memory_key_export is not None:
                if secret_entry is None:
                    raise BackupError("Portable memory key export is missing from the authenticated manifest.")
                if (
                    len(memory_key_export) != secret_entry["size"]
                    or not hmac.compare_digest(
                        hashlib.sha256(memory_key_export).hexdigest(), secret_entry["sha256"],
                    )
                ):
                    raise BackupError("Portable memory key export failed integrity validation.")
                if not import_memory_key:
                    raise BackupError("This backup contains a portable memory key. Explicitly enable memory-key import to restore it safely.")
                if keyring_module is None:
                    raise BackupError("A secure OS keyring is required to import portable encrypted memory.")
                try:
                    identity_payload = json.loads(
                        (stage / ".yuki" / "profile_identity.json").read_text(encoding="utf-8")
                    )
                    if (
                        not isinstance(identity_payload, dict)
                        or identity_payload.get("schema_version") != 1
                        or not isinstance(identity_payload.get("profile_id"), str)
                    ):
                        raise ValueError("invalid restored profile identity")
                    profile_id = identity_payload["profile_id"]
                    from core.profile_identity import profile_memory_keyring_account
                    profile_memory_keyring_account(profile_id)
                    wrapped = json.loads(memory_key_export.decode("utf-8"))
                    if (
                        not isinstance(wrapped, dict)
                        or set(wrapped) != {"schema_version", "profile_id", "nonce", "ciphertext"}
                        or wrapped.get("schema_version") != 1
                        or wrapped.get("profile_id") != profile_id
                        or not isinstance(wrapped.get("nonce"), str)
                        or not isinstance(wrapped.get("ciphertext"), str)
                    ):
                        raise ValueError("invalid wrapped memory key envelope")
                    memory_nonce = base64.b64decode(wrapped["nonce"], validate=True)
                    wrapped_ciphertext = base64.b64decode(wrapped["ciphertext"], validate=True)
                    if len(memory_nonce) != NONCE_BYTES or len(wrapped_ciphertext) < 16:
                        raise ValueError("invalid wrapped memory key payload")
                    memory_aad = b"yuki-memory-key-export:v1:" + profile_id.encode("ascii")
                    memory_key_export = AESGCM(_derive_memory_wrap_key(key, salt)).decrypt(
                        memory_nonce, wrapped_ciphertext, memory_aad,
                    )
                except Exception as exc:
                    raise BackupError("Portable memory key envelope authentication failed.") from exc
            if set(expected) != set(actual):
                raise BackupError("Backup manifest does not match archived files.")
            if os.name == "posix":
                # Restore personal data with private permissions regardless of
                # the caller's umask or archive-supplied mode bits.
                for path in sorted(stage.rglob("*"), key=lambda item: len(item.parts), reverse=True):
                    os.chmod(path, 0o700 if path.is_dir() else 0o600)
            for rel, path in actual.items():
                entry = expected[rel]
                if path.stat().st_size != entry["size"] or not hmac.compare_digest(_sha256_file(path), entry["sha256"]):
                    raise BackupError(f"Backup integrity check failed: {rel}")
                if path.suffix.lower() in SQLITE_SUFFIXES:
                    db = sqlite3.connect(path)
                    try:
                        check = db.execute("PRAGMA integrity_check").fetchone()
                        if not check or check[0] != "ok":
                            raise BackupError(f"Restored SQLite database is invalid: {rel}")
                    finally:
                        db.close()
            _fsync_staged_tree(stage)
            if target.exists():
                if any(target.iterdir()):
                    raise BackupError("Restore destination changed; refusing to overwrite data.")
                target.rmdir()
            target.parent.mkdir(parents=True, exist_ok=True)
            imported_key = False
            imported_account = None
            if memory_key_export is not None:
                try:
                    identity_payload = json.loads(
                        (stage / ".yuki" / "profile_identity.json").read_text(encoding="utf-8")
                    )
                    if (
                        not isinstance(identity_payload, dict)
                        or identity_payload.get("schema_version") != 1
                        or not isinstance(identity_payload.get("profile_id"), str)
                    ):
                        raise ValueError("invalid restored profile identity")
                    profile_id = identity_payload["profile_id"]
                    from core.profile_identity import profile_memory_keyring_account
                    imported_account = profile_memory_keyring_account(profile_id)
                    from companion.secure_memory import EncryptedMemoryStore
                    imported_key = EncryptedMemoryStore.import_key_from_encrypted_backup(
                        memory_key_export, profile_id, keyring_module=keyring_module,
                        memory_path=stage / ".yuki" / "memory.enc.json",
                    )
                except Exception as exc:
                    detail = str(exc).lower()
                    if "outcome is uncertain" in detail or "could not be removed" in detail:
                        raise BackupError(
                            "Portable memory keyring state requires manual recovery; preserve the destination keyring entry and inspect it before retrying restore."
                        ) from exc
                    raise BackupError("Portable memory key could not be safely installed in the destination OS keyring (metadata may be invalid or the keyring unavailable).") from exc
            try:
                _rename_directory_noreplace(stage, target)
                publication_state["published"] = True
            except Exception as exc:
                if imported_key and imported_account is not None:
                    try:
                        keyring_module.delete_password("yuki-companion-memory", imported_account)
                    except Exception as rollback_error:
                        raise BackupError("Restore publication failed and the newly imported key could not be removed from the OS keyring; preserve the keyring entry and retry recovery.") from rollback_error
                raise
            try:
                _fsync_directory(target.parent)
            except OSError as exc:
                raise BackupError("Restore was published, but filesystem durability could not be confirmed; verify the destination before retrying.") from exc
            return {
                "destination": str(target),
                "file_count": len(actual) + (1 if memory_key_export is not None else 0),
                "size_bytes": total,
                "memory_key_imported": memory_key_export is not None,
            }
        except (tarfile.TarError, OSError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, BackupError):
                raise
            raise BackupError("Backup contents are invalid; no existing data was overwritten.") from exc
