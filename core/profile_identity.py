"""Stable, non-secret identity for one private Yuki desktop profile."""
from __future__ import annotations

import json
import os
import stat
import uuid
from pathlib import Path


_PROFILE_ID_FILENAME = "profile_identity.json"
_MAX_PROFILE_ID_BYTES = 1024


class ProfileIdentityError(RuntimeError):
    """Raised when a profile identity cannot be read or safely created."""


def _read_profile_id(path: Path) -> str:
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ProfileIdentityError("Yuki profile identity is not a private regular file.")
        if info.st_size <= 0 or info.st_size > _MAX_PROFILE_ID_BYTES:
            raise ProfileIdentityError("Yuki profile identity file has an invalid size.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
                or opened.st_size <= 0
                or opened.st_size > _MAX_PROFILE_ID_BYTES
            ):
                raise ProfileIdentityError("Yuki profile identity changed while opening.")
            chunks = []
            remaining = _MAX_PROFILE_ID_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, min(remaining, 512))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
            after = os.fstat(descriptor)
            if (
                (after.st_dev, after.st_ino) != (opened.st_dev, opened.st_ino)
                or after.st_nlink != 1
                or after.st_size != opened.st_size
                or after.st_mtime_ns != opened.st_mtime_ns
                or after.st_ctime_ns != opened.st_ctime_ns
            ):
                raise ProfileIdentityError("Yuki profile identity changed while reading.")
        finally:
            os.close(descriptor)
        if len(raw) > _MAX_PROFILE_ID_BYTES:
            raise ProfileIdentityError("Yuki profile identity file exceeds its size limit.")
        payload = json.loads(raw.decode("utf-8"))
        if (
            not isinstance(payload, dict)
            or type(payload.get("schema_version")) is not int
            or payload.get("schema_version") != 1
        ):
            raise ValueError("invalid profile identity schema")
        value = payload.get("profile_id")
        parsed = uuid.UUID(value) if isinstance(value, str) else None
        if parsed is None or str(parsed) != value:
            raise ValueError("invalid profile identity")
        return str(parsed)
    except ProfileIdentityError:
        raise
    except FileNotFoundError:
        raise
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise ProfileIdentityError("Yuki profile identity is unreadable; preserve the profile and recover it before continuing.") from exc


def load_or_create_profile_id(profile_root: str | Path) -> str:
    """Read or atomically create a stable UUID; never replace an existing invalid file."""
    root = Path(profile_root).expanduser()
    if root.is_symlink() or not root.is_dir():
        raise ProfileIdentityError("Yuki profile directory is unavailable or unsafe.")
    path = root / _PROFILE_ID_FILENAME
    try:
        return _read_profile_id(path)
    except FileNotFoundError:
        pass
    profile_id = str(uuid.uuid4())
    payload = json.dumps(
        {"schema_version": 1, "profile_id": profile_id},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    import tempfile
    descriptor, temporary_name = tempfile.mkstemp(prefix=".yuki-profile-id-", dir=str(root))
    temporary = Path(temporary_name)
    try:
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # Hard-link publication is atomic and never replaces an existing identity.
            os.link(temporary, path)
        except FileExistsError:
            return _read_profile_id(path)
        if os.name == "posix":
            directory_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    except Exception as exc:
        try:
            os.close(descriptor)
        except OSError:
            pass
        raise ProfileIdentityError("Yuki could not durably create its profile identity.") from exc
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return profile_id


def profile_memory_keyring_account(profile_id: str) -> str:
    """Return a bounded, profile-scoped OS-keyring account identifier."""
    try:
        canonical = str(uuid.UUID(profile_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("profile_id must be a canonical UUID.") from exc
    if canonical != profile_id:
        raise ValueError("profile_id must be a canonical UUID.")
    return "profile:" + canonical



def profile_memory_namespace(profile_id: str, actor_id: str) -> str:
    """Stable opaque namespace for one authenticated account in a profile."""
    import hashlib
    try:
        canonical = str(uuid.UUID(profile_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("profile_id must be a canonical UUID.") from exc
    if canonical != profile_id:
        raise ValueError("profile_id must be a canonical UUID.")
    if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 256:
        raise ValueError("actor_id must be non-empty bounded text.")
    material = b"yuki-desktop-memory-account:v1\0" + canonical.encode("ascii") + b"\0" + actor_id.encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def account_memory_keyring_account(profile_id: str, actor_id: str) -> str:
    """Opaque OS-keyring label for one authenticated account."""
    return "account:" + profile_memory_namespace(profile_id, actor_id)


def account_memory_filename(profile_id: str, actor_id: str) -> str:
    """Opaque ciphertext filename for one authenticated account."""
    return "memory-" + profile_memory_namespace(profile_id, actor_id) + ".enc.json"
