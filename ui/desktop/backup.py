"""Portable authenticated encrypted backups for Yuki desktop data.

Backups use a user-supplied passphrase (scrypt + AES-256-GCM). An opt-in
portable-memory option embeds the profile key only inside the encrypted archive;
it is never staged as a plaintext file. The source is never modified. The first implementation is deliberately bounded to 512 MiB
of uncompressed backup data to keep memory use predictable.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import shutil
import stat
import sqlite3
import sys
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path, PurePosixPath

from core.json_file_store import strict_json_loads
from typing import Mapping

MAGIC = b"YUKIBK1\0"
SALT_BYTES = 16
NONCE_BYTES = 12
MAX_BACKUP_BYTES = 512 * 1024 * 1024
MAX_FILES = 10_000
SQLITE_SUFFIXES = {".sqlite", ".sqlite3", ".db"}


class BackupError(RuntimeError):
    """Raised when a backup cannot be safely created or restored."""


def _publish_directory_noreplace(source: Path, destination: Path) -> None:
    """Atomically publish a staged directory only when the destination is absent.

    POSIX rename() may replace an existing empty directory. Use the native
    exclusive-rename primitive where available so a concurrently-created
    destination is never silently displaced. Windows os.rename already has
    no-replace semantics for an existing destination.
    """
    if os.name == "nt":
        os.rename(source, destination)
        return

    libc = ctypes.CDLL(None, use_errno=True)
    source_bytes = os.fsencode(source)
    destination_bytes = os.fsencode(destination)
    at_fdcwd = -100

    if sys.platform.startswith("linux"):
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is None:
            raise BackupError("This Linux system does not expose atomic no-replace directory publication.")
        renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        renameat2.restype = ctypes.c_int
        result = renameat2(at_fdcwd, source_bytes, at_fdcwd, destination_bytes, 1)  # RENAME_NOREPLACE
    elif sys.platform == "darwin":
        renamex_np = getattr(libc, "renamex_np", None)
        if renamex_np is None:
            raise BackupError("This macOS system does not expose exclusive directory publication.")
        renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        renamex_np.restype = ctypes.c_int
        result = renamex_np(source_bytes, destination_bytes, 0x00000004)  # RENAME_EXCL
    else:
        raise BackupError("Atomic no-replace restore publication is unavailable on this platform.")

    if result != 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number), str(destination))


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


def _inventory(root: Path) -> list[Path]:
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
            if item.is_symlink() or not item.is_file():
                raise BackupError("Backup source contains an unsupported file.")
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
    return tuple(part.casefold() for part in path.parts)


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


def _read_regular_file_nofollow(path: Path) -> bytes:
    """Read a regular file without following symlinks in any path component."""
    path = Path(path)
    if os.name == "posix" and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
        try:
            directory_fd = os.open("/", flags)
        except OSError as exc:
            raise BackupError("Backup source path could not be safely opened.") from exc
        try:
            parts = path.absolute().parts[1:]
            for component in parts[:-1]:
                next_fd = os.open(component, flags, dir_fd=directory_fd)
                os.close(directory_fd)
                directory_fd = next_fd
            file_flags = os.O_RDONLY | os.O_NOFOLLOW
            descriptor = os.open(parts[-1], file_flags, dir_fd=directory_fd)
        except OSError as exc:
            raise BackupError("Backup source changed or became unsafe while being read.") from exc
        finally:
            os.close(directory_fd)
    else:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            descriptor = os.open(path, flags)
        except OSError as exc:
            raise BackupError("Backup source changed or became unsafe while being read.") from exc
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise BackupError("Backup source changed to a non-regular file while being read.")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            chunks = []
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
        after = os.fstat(descriptor)
        if (
            before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
        ):
            raise BackupError("Backup source changed while being read; retry after writes stop.")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_encrypted_backup(
    source: Path, destination: Path, passphrase: str, *,
    additional_files: Mapping[str, Path] | None = None,
    additional_roots: Mapping[str, Path] | None = None,
    memory_key_export: bytes | None = None,
    memory_actor_id: str | None = None,
) -> dict:
    AESGCM, Scrypt = _crypto()
    src = source.expanduser()
    dst = destination.expanduser()
    if src.is_symlink() or dst.is_symlink():
        raise BackupError("Backup source and destination must not be symbolic links.")
    root = src.resolve(strict=True)
    output = dst.resolve()
    if root == output or root in output.parents:
        raise BackupError("Backup output must be outside the source data directory.")
    files = _inventory(root)
    # The backup is a restorable Yuki_HOME package: desktop state lives in .yuki/ and the configured workspace is a sibling directory.
    archive_items = [('.yuki/' + p.relative_to(root).as_posix(), p) for p in files]
    used_paths = {_portable_archive_key(_safe_archive_path(rel)) for rel, _ in archive_items}
    for prefix, additional_root in (additional_roots or {}).items():
        safe_prefix = _safe_archive_path(prefix)
        if safe_prefix.as_posix() != "workspace":
            raise BackupError("Additional backup directories must be placed under workspace/.")
        extra_root = Path(additional_root).expanduser()
        if extra_root.is_symlink():
            raise BackupError("Additional backup directory must not be a symbolic link.")
        try:
            extra_root = extra_root.resolve(strict=True)
        except OSError as exc:
            raise BackupError("An additional backup directory is unavailable.") from exc
        if extra_root == root or extra_root in root.parents or root in extra_root.parents:
            raise BackupError("Additional backup directories must be separate from the desktop profile.")
        if extra_root == output or extra_root in output.parents:
            raise BackupError("Backup output must be outside every source data directory.")
        for extra_file in _inventory(extra_root):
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
        if not safe_relative.as_posix().startswith((".yuki/", "workspace/")):
            raise BackupError("Additional backup files must be placed under .yuki/ or workspace/.")
        portable_key = _portable_archive_key(safe_relative)
        if portable_key in used_paths:
            raise BackupError("Additional backup file collides with an existing archive path.")
        used_paths.add(portable_key)
        item = Path(external_path).expanduser()
        try:
            info = item.lstat()
        except OSError as exc:
            raise BackupError("An additional backup file is unavailable.") from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BackupError("Additional backup source must be a private regular file.")
        # Normalize symlinked parent aliases (for example macOS /var -> /private/var)
        # while retaining a no-follow check on the final file component.
        try:
            canonical_item = item.parent.resolve(strict=True) / item.name
            canonical_info = canonical_item.lstat()
        except OSError as exc:
            raise BackupError("An additional backup file is unavailable.") from exc
        if (
            stat.S_ISLNK(canonical_info.st_mode)
            or not stat.S_ISREG(canonical_info.st_mode)
            or canonical_info.st_nlink != 1
            or (canonical_info.st_dev, canonical_info.st_ino) != (info.st_dev, info.st_ino)
        ):
            raise BackupError("Additional backup source changed or became unsafe.")
        archive_items.append((safe_relative.as_posix(), canonical_item))
    salt = os.urandom(SALT_BYTES)
    nonce = os.urandom(NONCE_BYTES)
    key = _derive(passphrase, salt, Scrypt)
    if memory_key_export is not None:
        if not isinstance(memory_key_export, bytes) or not 1 <= len(memory_key_export) <= 2048:
            raise BackupError("Portable memory key export is invalid.")
        try:
            key_metadata = strict_json_loads(memory_key_export.decode("utf-8"))
            if not isinstance(key_metadata, dict) or not isinstance(key_metadata.get("profile_id"), str):
                raise ValueError("invalid key metadata")
            from core.profile_identity import (
                profile_memory_keyring_account, profile_memory_namespace,
            )
            profile_id = key_metadata["profile_id"]
            profile_memory_keyring_account(profile_id)
            identity = strict_json_loads((root / "profile_identity.json").read_text(encoding="utf-8"))
            identity_version = identity.get("schema_version")
            if (
                isinstance(identity_version, bool)
                or not isinstance(identity_version, int)
                or identity_version != 1
                or identity.get("profile_id") != profile_id
            ):
                raise ValueError("profile identity mismatch")
            schema_version = key_metadata.get("schema_version")
            if isinstance(schema_version, bool) or not isinstance(schema_version, int):
                raise ValueError("invalid memory key schema version")
            if schema_version == 1:
                if (
                    set(key_metadata) != {"schema_version", "profile_id", "key"}
                    or memory_actor_id is not None
                ):
                    raise ValueError("legacy key export cannot be used for an account-bound backup")
                memory_aad = b"yuki-memory-key-export:v1:" + profile_id.encode("ascii")
                wrapped_metadata = {
                    "schema_version": 1, "profile_id": profile_id,
                }
            elif schema_version == 2:
                if set(key_metadata) != {"schema_version", "profile_id", "account_namespace", "key"}:
                    raise ValueError("invalid account key metadata")
                expected_namespace = profile_memory_namespace(profile_id, memory_actor_id or "")
                if not hmac.compare_digest(key_metadata.get("account_namespace", ""), expected_namespace):
                    raise ValueError("authenticated account does not match exported key")
                memory_aad = b"yuki-memory-key-export:v2:" + profile_id.encode("ascii") + b":" + expected_namespace.encode("ascii")
                wrapped_metadata = {
                    "schema_version": 2, "profile_id": profile_id,
                    "account_namespace": expected_namespace,
                }
            else:
                raise ValueError("unsupported key metadata version")
            if not isinstance(key_metadata.get("key"), str) or len(base64.b64decode(key_metadata["key"], validate=True)) != 32:
                raise ValueError("invalid key bytes")
            memory_nonce = os.urandom(NONCE_BYTES)
            wrapped_key = AESGCM(_derive_memory_wrap_key(key, salt)).encrypt(
                memory_nonce, memory_key_export, memory_aad,
            )
            memory_key_export = json.dumps({
                **wrapped_metadata,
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
                    src_db = sqlite3.connect(item.resolve().as_uri() + "?mode=ro", uri=True)
                    try:
                        # Close the temporary file handle before SQLite opens it (required on Windows).
                        with tempfile.TemporaryDirectory() as snapshot_dir:
                            snapshot_path = Path(snapshot_dir) / "snapshot.sqlite3"
                            target_db = sqlite3.connect(snapshot_path)
                            try:
                                src_db.backup(target_db)
                                check = target_db.execute("PRAGMA integrity_check").fetchone()
                                if not check or check[0] != "ok":
                                    raise BackupError(f"SQLite integrity check failed: {rel}")
                                target_db.commit()
                            finally:
                                target_db.close()
                            payload = snapshot_path.read_bytes()
                    finally:
                        src_db.close()
                elif not isinstance(item, bytes):
                    payload = _read_regular_file_nofollow(item)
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
                {"schema_version": 2, "product": "Yuki Desktop", "layout": "yuki-home", "files": manifest_files},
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
    memory_actor_id: str | None = None,
) -> dict:
    AESGCM, Scrypt = _crypto()
    backup_path = backup.expanduser()
    target_path = destination.expanduser()
    if backup_path.is_symlink() or target_path.is_symlink():
        raise BackupError("Backup and restore destination must not be symbolic links.")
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
    with tempfile.TemporaryDirectory(prefix=".yuki-restore-", dir=str(target.parent)) as tmp:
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
                    name = _safe_archive_path(member.name)
                    portable_name = _portable_archive_key(name)
                    if member.name in seen or portable_name in seen_portable:
                        raise BackupError("Backup contains duplicate or cross-platform-colliding paths.")
                    seen.add(member.name)
                    seen_portable.add(portable_name)
                    if member.name == "YUKI_BACKUP_MANIFEST.json":
                        manifest_limit = 2 * 1024 * 1024
                        if not member.isfile() or member.size > manifest_limit:
                            raise BackupError("Backup manifest is not a bounded regular file.")
                        stream = archive.extractfile(member)
                        if stream is None:
                            raise BackupError("Backup manifest cannot be read.")
                        manifest_bytes = stream.read(manifest_limit + 1)
                        if len(manifest_bytes) != member.size or len(manifest_bytes) > manifest_limit:
                            raise BackupError("Backup manifest is truncated or oversized.")
                        manifest = strict_json_loads(manifest_bytes.decode("utf-8"))
                        continue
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
            manifest_version = manifest.get("schema_version") if isinstance(manifest, dict) else None
            if (
                not isinstance(manifest, dict)
                or isinstance(manifest_version, bool)
                or not isinstance(manifest_version, int)
                or manifest_version not in {1, 2}
            ):
                raise BackupError("Backup manifest is missing or unsupported.")
            schema_version = manifest_version
            if schema_version == 2 and manifest.get("layout") != "yuki-home":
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
                    or rel in expected
                ):
                    raise BackupError("Backup manifest entry is invalid or duplicated.")
                try:
                    rel = _safe_archive_path(rel).as_posix()
                except BackupError as exc:
                    raise BackupError("Backup manifest contains an unsafe path.") from exc
                if schema_version == 2 and not rel.startswith((".yuki/", "workspace/")):
                    raise BackupError("Backup manifest contains a path outside the Yuki profile package.")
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
            if schema_version == 2:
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
                if import_memory_key:
                    if keyring_module is None:
                        raise BackupError("A secure OS keyring is required to import portable encrypted memory.")
                    try:
                        identity_payload = strict_json_loads(
                            (stage / ".yuki" / "profile_identity.json").read_text(encoding="utf-8")
                        )
                        identity_version = (
                            identity_payload.get("schema_version")
                            if isinstance(identity_payload, dict)
                            else None
                        )
                        if (
                            not isinstance(identity_payload, dict)
                            or isinstance(identity_version, bool)
                            or not isinstance(identity_version, int)
                            or identity_version != 1
                            or not isinstance(identity_payload.get("profile_id"), str)
                        ):
                            raise ValueError("invalid restored profile identity")
                        profile_id = identity_payload["profile_id"]
                        from core.profile_identity import profile_memory_keyring_account, profile_memory_namespace
                        profile_memory_keyring_account(profile_id)
                        wrapped = strict_json_loads(memory_key_export.decode("utf-8"))
                        if not isinstance(wrapped, dict) or wrapped.get("profile_id") != profile_id:
                            raise ValueError("invalid wrapped memory key envelope")
                        schema_version = wrapped.get("schema_version")
                        if isinstance(schema_version, bool) or not isinstance(schema_version, int):
                            raise ValueError("invalid wrapped memory key schema version")
                        if schema_version == 1:
                            if set(wrapped) != {"schema_version", "profile_id", "nonce", "ciphertext"} or memory_actor_id is not None:
                                raise ValueError("legacy memory key cannot be restored into an account-bound session")
                            memory_aad = b"yuki-memory-key-export:v1:" + profile_id.encode("ascii")
                        elif schema_version == 2:
                            if set(wrapped) != {"schema_version", "profile_id", "account_namespace", "nonce", "ciphertext"}:
                                raise ValueError("invalid account memory key envelope")
                            expected_namespace = profile_memory_namespace(profile_id, memory_actor_id or "")
                            if not hmac.compare_digest(wrapped.get("account_namespace", ""), expected_namespace):
                                raise ValueError("authenticated destination account does not match backup owner")
                            memory_aad = b"yuki-memory-key-export:v2:" + profile_id.encode("ascii") + b":" + expected_namespace.encode("ascii")
                        else:
                            raise ValueError("unsupported wrapped key version")
                        if not isinstance(wrapped.get("nonce"), str) or not isinstance(wrapped.get("ciphertext"), str):
                            raise ValueError("invalid wrapped key fields")
                        memory_nonce = base64.b64decode(wrapped["nonce"], validate=True)
                        wrapped_ciphertext = base64.b64decode(wrapped["ciphertext"], validate=True)
                        if len(memory_nonce) != NONCE_BYTES or len(wrapped_ciphertext) < 16:
                            raise ValueError("invalid wrapped memory key payload")
                        memory_key_export = AESGCM(_derive_memory_wrap_key(key, salt)).decrypt(
                            memory_nonce, wrapped_ciphertext, memory_aad,
                        )
                    except Exception as exc:
                        raise BackupError("Portable memory key account envelope authentication failed.") from exc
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
                if not target.is_dir() or any(target.iterdir()):
                    raise BackupError("Restore destination changed; refusing to overwrite data.")
                target.rmdir()
            target.parent.mkdir(parents=True, exist_ok=True)
            imported_key = False
            imported_account = None
            if memory_key_export is not None and import_memory_key:
                try:
                    identity_payload = strict_json_loads(
                        (stage / ".yuki" / "profile_identity.json").read_text(encoding="utf-8")
                    )
                    if (
                        not isinstance(identity_payload, dict)
                        or identity_payload.get("schema_version") != 1
                        or not isinstance(identity_payload.get("profile_id"), str)
                    ):
                        raise ValueError("invalid restored profile identity")
                    profile_id = identity_payload["profile_id"]
                    from core.profile_identity import (
                        account_memory_filename, account_memory_keyring_account,
                        profile_memory_keyring_account,
                    )
                    wrapped_metadata = strict_json_loads(memory_key_export.decode("utf-8"))
                    if wrapped_metadata.get("schema_version") == 2:
                        if memory_actor_id is None:
                            raise ValueError("authenticated destination account is required")
                        imported_account = account_memory_keyring_account(profile_id, memory_actor_id)
                        memory_path = stage / ".yuki" / account_memory_filename(profile_id, memory_actor_id)
                        import_actor_id = memory_actor_id
                    else:
                        imported_account = profile_memory_keyring_account(profile_id)
                        memory_path = stage / ".yuki" / "memory.enc.json"
                        import_actor_id = None
                    from companion.secure_memory import EncryptedMemoryStore
                    imported_key = EncryptedMemoryStore.import_key_from_encrypted_backup(
                        memory_key_export, profile_id, keyring_module=keyring_module,
                        memory_path=memory_path, actor_id=import_actor_id,
                    )
                except Exception as exc:
                    raise BackupError("Portable memory key import could not be confirmed. The OS keyring may already contain the imported key if it failed after writing; the restore directory was not published. Verify the destination keyring before retrying.") from exc
            try:
                _publish_directory_noreplace(stage, target)
            except Exception as exc:
                if imported_key and imported_account is not None:
                    # keyring has no atomic compare-and-delete operation. A
                    # read-then-delete rollback could erase a concurrent
                    # replacement, so retain the entry for explicit recovery.
                    raise BackupError(
                        "Restore publication failed; the memory keyring entry was retained "
                        "because safe compare-and-delete is unavailable. Verify the entry "
                        "before retrying the restore."
                    ) from exc
                raise
            try:
                _fsync_directory(target.parent)
            except OSError as exc:
                raise BackupError("Restore was published, but filesystem durability could not be confirmed; verify the destination before retrying.") from exc
            return {
                "destination": str(target),
                "file_count": len(actual) + (1 if memory_key_export is not None else 0),
                "size_bytes": total,
                "memory_key_imported": imported_key,
            }
        except (tarfile.TarError, OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            if isinstance(exc, BackupError):
                raise
            raise BackupError("Backup contents are invalid; no existing data was overwritten.") from exc
