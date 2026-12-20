"""Immutable, content-addressed staging for reviewed skill artifacts.

This store accepts bytes only from trusted in-process/operator ingestion. It is
not exposed by the HTTP proposal API and never imports or executes candidate
code. The SHA-256 digest is the stable artifact identifier.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat

_MAX_ARTIFACT_BYTES = 2 * 1024 * 1024
_SHA256_LENGTH = 64


class SkillArtifactStoreError(ValueError):
    """Artifact staging or integrity verification failed."""


class ImmutableSkillArtifactStore:
    """Store bounded artifact bytes under a private content-addressed root."""

    def __init__(self, root: str | Path, *, max_bytes: int = _MAX_ARTIFACT_BYTES):
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= _MAX_ARTIFACT_BYTES:
            raise ValueError("max_bytes_out_of_range")
        raw_root = Path(root).expanduser()
        if raw_root.is_symlink():
            raise SkillArtifactStoreError("artifact_root_must_not_be_symlink")
        raw_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if raw_root.is_symlink() or not raw_root.is_dir():
            raise SkillArtifactStoreError("artifact_root_must_be_directory")
        self.root = raw_root.resolve(strict=True)
        self.max_bytes = max_bytes
        if os.name != "nt":
            self.root.chmod(0o700)

    @staticmethod
    def _digest(value: str) -> str:
        if not isinstance(value, str) or len(value) != _SHA256_LENGTH:
            raise SkillArtifactStoreError("artifact_digest_invalid")
        if any(ch not in "0123456789abcdef" for ch in value):
            raise SkillArtifactStoreError("artifact_digest_invalid")
        return value

    def _path(self, digest: str) -> Path:
        digest = self._digest(digest)
        directory = self.root / digest[:2]
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass
        # Also sync on the already-exists path: a prior interrupted attempt may
        # have created the directory but failed before persisting its parent.
        self._fsync_directory(self.root)
        if directory.is_symlink() or not directory.is_dir():
            raise SkillArtifactStoreError("artifact_shard_directory_unsafe")
        resolved = directory.resolve(strict=True)
        if resolved.parent != self.root:
            raise SkillArtifactStoreError("artifact_shard_directory_escape")
        if os.name != "nt":
            resolved.chmod(0o700)
        return resolved / digest[2:]

    def stage(self, artifact: bytes) -> dict[str, object]:
        """Atomically create a content-addressed immutable artifact record."""
        if not isinstance(artifact, bytes) or not artifact:
            raise SkillArtifactStoreError("artifact_bytes_required")
        if len(artifact) > self.max_bytes:
            raise SkillArtifactStoreError("artifact_too_large")
        digest = hashlib.sha256(artifact).hexdigest()
        target = self._path(digest)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        try:
            descriptor = os.open(str(target), flags, 0o600)
        except FileExistsError:
            existing = self.read(digest)
            if existing != artifact:
                raise SkillArtifactStoreError("existing_content_addressed_artifact_corrupt")
        else:
            try:
                view = memoryview(artifact)
                offset = 0
                while offset < len(view):
                    written = os.write(descriptor, view[offset:])
                    if written <= 0:
                        raise SkillArtifactStoreError("artifact_write_incomplete")
                    offset += written
                os.fsync(descriptor)
            except Exception:
                try:
                    os.close(descriptor)
                finally:
                    try:
                        target.unlink()
                    except OSError:
                        pass
                raise
            else:
                os.close(descriptor)
        # Persist the directory entry as well as file contents. Do this for
        # both new and pre-existing artifacts so a retry repairs a prior
        # interrupted directory-sync attempt.
        self._fsync_directory(target.parent)
        return {"artifact_id": digest, "sha256": digest, "size_bytes": len(artifact)}

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        """Durably persist directory-entry changes on POSIX filesystems."""
        if os.name == "nt":
            return
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        descriptor = os.open(str(directory), flags)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def read(self, artifact_id: str) -> bytes:
        """Read and re-hash a staged artifact; reject symlinks and tampering."""
        digest = self._digest(artifact_id)
        target = self._path(digest)
        try:
            info = target.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise SkillArtifactStoreError("artifact_file_type_unsafe")
            if info.st_size <= 0 or info.st_size > self.max_bytes:
                raise SkillArtifactStoreError("artifact_size_invalid")
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(str(target), flags)
            try:
                opened = os.fstat(descriptor)
                if not stat.S_ISREG(opened.st_mode) or opened.st_size > self.max_bytes:
                    raise SkillArtifactStoreError("artifact_changed_during_open")
                chunks = []
                total = 0
                while True:
                    chunk = os.read(descriptor, min(65536, self.max_bytes + 1 - total))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise SkillArtifactStoreError("artifact_size_invalid")
                    chunks.append(chunk)
                data = b"".join(chunks)
            finally:
                os.close(descriptor)
        except SkillArtifactStoreError:
            raise
        except OSError as exc:
            raise SkillArtifactStoreError("artifact_unavailable_or_unsafe") from exc
        if hashlib.sha256(data).hexdigest() != digest:
            raise SkillArtifactStoreError("artifact_digest_mismatch")
        return data
