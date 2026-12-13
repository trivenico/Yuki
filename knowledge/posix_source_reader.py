"""Identity-bearing, bounded POSIX reader for authorized workspace sources.

Separate from recursive search and Knowledge Core. The configured workspace
root is trusted configuration; descendants use pinned descriptor-relative opens.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import os
import stat
from typing import Callable


class SecureSourceReadError(PermissionError):
    """A source could not be read under the required security contract."""


@dataclass(frozen=True)
class PosixFileIdentity:
    device: int
    inode: int
    link_count: int
    size: int
    mtime_ns: int
    ctime_ns: int


@dataclass(frozen=True)
class SecureSourceRead:
    relative_path: str
    identity: PosixFileIdentity
    byte_count: int
    sha256: str
    content: bytes


AuthorizationCheck = Callable[[str, PosixFileIdentity, str], bool]


class PosixSecureSourceReader:
    """Read one source beneath a pinned root and authorize its opened identity.

    The callback runs immediately before and after reading. It must return
    literal True and resolve fresh session, workspace-membership, and policy
    state on every call. Phases are before_read and after_read.

    This is not a filesystem snapshot. Metadata changes during reading are
    rejected and the digest identifies exactly the bytes returned. Callers
    must reauthorize and compare identity/digest before committing ingestion.
    """

    def __init__(self, workspace_root, *, authorize: AuthorizationCheck,
                 trusted_mount_topology: bool, max_bytes: int = 256 * 1024):
        if os.name != "posix" or not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd:
            raise SecureSourceReadError("POSIX no-follow descriptor access is unavailable")
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= 16 * 1024 * 1024:
            raise ValueError("max_bytes must be between 1 and 16777216")
        if not callable(authorize):
            raise TypeError("authorize callback is required")
        if trusted_mount_topology is not True:
            raise SecureSourceReadError(
                "workspace mount topology must be explicitly trusted by the caller"
            )
        # The configured root is trusted. Descendant components are not.
        root = os.path.realpath(os.fspath(workspace_root))
        root_fd = None
        try:
            root_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW)
            if not stat.S_ISDIR(os.fstat(root_fd).st_mode):
                raise OSError("configured root is not a directory")
        except OSError as exc:
            if root_fd is not None:
                try:
                    os.close(root_fd)
                except OSError:
                    pass
            raise SecureSourceReadError("workspace root could not be pinned") from exc
        self._root_fd = root_fd
        self._authorize = authorize
        self._max_bytes = max_bytes
        self._closed = False

    def close(self):
        if not self._closed:
            os.close(self._root_fd)
            self._closed = True

    def __enter__(self):
        if self._closed:
            raise SecureSourceReadError("reader is closed")
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    @staticmethod
    def _normalize(relative_path):
        if not isinstance(relative_path, str) or not relative_path or len(relative_path) > 1000:
            raise SecureSourceReadError("source path must be bounded relative text")
        if "\x00" in relative_path or "\\" in relative_path:
            raise SecureSourceReadError("source path contains an invalid character")
        # Validate the raw components before pathlib normalization. PurePosixPath
        # silently collapses repeated separators and "." components, which would
        # otherwise make malformed input appear canonical.
        if relative_path.startswith("/"):
            raise SecureSourceReadError("absolute paths and traversal are not allowed")
        parts = tuple(relative_path.split("/"))
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise SecureSourceReadError("empty, dot, and traversal components are not allowed")
        if any(part in (".git", ".ssh", ".aws", ".config") for part in parts):
            raise SecureSourceReadError("source path is excluded")
        return "/".join(parts), parts

    def _check(self, path, identity, phase):
        try:
            allowed = self._authorize(path, identity, phase)
        except Exception as exc:
            raise SecureSourceReadError("source authorization is unavailable") from exc
        if allowed is not True:
            raise SecureSourceReadError("source authorization denied")

    def read(self, relative_path):
        if self._closed:
            raise SecureSourceReadError("reader is closed")
        normalized, parts = self._normalize(relative_path)
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
        opened = []
        try:
            current = os.dup(self._root_fd)
            opened.append(current)
            for component in parts[:-1]:
                child = os.open(component, directory_flags, dir_fd=current)
                opened.append(child)
                current = child
            file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0),
                              dir_fd=current)
            opened.append(file_fd)
            before_stat = os.fstat(file_fd)
            if not stat.S_ISREG(before_stat.st_mode) or before_stat.st_nlink != 1:
                raise SecureSourceReadError("source must be a regular single-link file")
            if before_stat.st_size > self._max_bytes:
                raise SecureSourceReadError("source exceeds the configured byte limit")
            before = PosixFileIdentity(before_stat.st_dev, before_stat.st_ino, before_stat.st_nlink,
                                       before_stat.st_size, before_stat.st_mtime_ns, before_stat.st_ctime_ns)
            self._check(normalized, before, "before_read")
            chunks = []
            remaining = self._max_bytes + 1
            while remaining:
                chunk = os.read(file_fd, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            content = b"".join(chunks)
            if len(content) > self._max_bytes:
                raise SecureSourceReadError("source exceeds the configured byte limit")
            after_stat = os.fstat(file_fd)
            after = PosixFileIdentity(after_stat.st_dev, after_stat.st_ino, after_stat.st_nlink,
                                      after_stat.st_size, after_stat.st_mtime_ns, after_stat.st_ctime_ns)
            if (not stat.S_ISREG(after_stat.st_mode) or after_stat.st_nlink != 1
                    or before != after or len(content) != after_stat.st_size):
                raise SecureSourceReadError("source identity or metadata changed during read")
            self._check(normalized, after, "after_read")
            return SecureSourceRead(normalized, after, len(content),
                                    hashlib.sha256(content).hexdigest(), content)
        except SecureSourceReadError:
            raise
        except OSError as exc:
            raise SecureSourceReadError("source changed or could not be opened safely") from exc
        finally:
            for descriptor in reversed(opened):
                try:
                    os.close(descriptor)
                except OSError:
                    pass
