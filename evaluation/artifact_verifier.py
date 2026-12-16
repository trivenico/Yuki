"""Bounded, no-follow SHA-256 verification for local model artifact files.

This verifier hashes the exact regular file opened by the process. The
candidate-to-path resolver is trusted deployment code; callers must not pass
request-controlled filesystem paths. Multi-file model bundles require a
separate canonical manifest verifier and are deliberately not accepted here.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import stat
from typing import Callable

from evaluation.candidate_registry import EvaluationCandidate


class ArtifactVerificationError(RuntimeError):
    """Raised when an artifact cannot be safely opened or verified."""


class FileArtifactVerifier:
    """Verify one immutable artifact file beneath a trusted artifact root."""

    def __init__(
        self,
        artifact_root: str | Path,
        path_for_candidate: Callable[[EvaluationCandidate], str | Path],
        *,
        max_bytes: int = 100 * 1024 * 1024 * 1024,
        chunk_bytes: int = 1024 * 1024,
    ) -> None:
        if not callable(path_for_candidate):
            raise TypeError("path_for_candidate must be callable")
        if type(max_bytes) is not int or not 1 <= max_bytes <= 2**50:
            raise ValueError("max_bytes must be an integer between 1 and 2**50")
        if type(chunk_bytes) is not int or not 4096 <= chunk_bytes <= 16 * 1024 * 1024:
            raise ValueError("chunk_bytes must be between 4096 and 16 MiB")
        root = Path(artifact_root)
        if root.is_symlink():
            raise ArtifactVerificationError("artifact root must not be a symlink")
        try:
            resolved_root = root.resolve(strict=True)
            root_info = resolved_root.stat()
        except OSError as exc:
            raise ArtifactVerificationError("artifact root is unavailable") from exc
        if not stat.S_ISDIR(root_info.st_mode):
            raise ArtifactVerificationError("artifact root must be a directory")
        self.root = resolved_root
        self.path_for_candidate = path_for_candidate
        self.max_bytes = max_bytes
        self.chunk_bytes = chunk_bytes

    def __call__(self, candidate: EvaluationCandidate) -> bool:
        if not isinstance(candidate, EvaluationCandidate):
            raise TypeError("candidate must be an EvaluationCandidate")
        supplied = self.path_for_candidate(candidate)
        if not isinstance(supplied, (str, Path)) or not str(supplied).strip():
            raise ArtifactVerificationError("artifact resolver returned no path")
        requested = Path(supplied)
        if not requested.is_absolute():
            requested = self.root / requested
        try:
            # Reject symlinks in every path component beneath the trusted root.
            lexical = Path(os.path.abspath(requested))
            relative = lexical.relative_to(self.root)
            if not relative.parts or any(part in ("", ".", "..") for part in relative.parts):
                raise ArtifactVerificationError("artifact path must name a file beneath the root")
            cursor = self.root
            for part in relative.parts:
                cursor = cursor / part
                info = cursor.lstat()
                if stat.S_ISLNK(info.st_mode):
                    raise ArtifactVerificationError("artifact path contains a symlink")
            resolved = lexical.resolve(strict=True)
            if resolved != lexical or not resolved.is_relative_to(self.root):
                raise ArtifactVerificationError("artifact path escapes trusted root")
            before = resolved.stat()
        except ArtifactVerificationError:
            raise
        except (OSError, ValueError) as exc:
            raise ArtifactVerificationError("artifact path is unavailable or outside trusted root") from exc
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ArtifactVerificationError("artifact must be a single-link regular file")
        if before.st_size < 1 or before.st_size > self.max_bytes:
            raise ArtifactVerificationError("artifact size is outside configured bounds")

        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(resolved, flags)
        except OSError as exc:
            raise ArtifactVerificationError("artifact could not be opened safely") from exc
        try:
            opened = os.fstat(descriptor)
            if (
                not stat.S_ISREG(opened.st_mode)
                or opened.st_nlink != 1
                or opened.st_dev != before.st_dev
                or opened.st_ino != before.st_ino
                or opened.st_size != before.st_size
            ):
                raise ArtifactVerificationError("artifact changed while being opened")
            digest = hashlib.sha256()
            total = 0
            while True:
                chunk = os.read(descriptor, self.chunk_bytes)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_bytes:
                    raise ArtifactVerificationError("artifact exceeds configured size bound")
                digest.update(chunk)
            after = os.fstat(descriptor)
            if (
                total != opened.st_size
                or after.st_size != opened.st_size
                or after.st_mtime_ns != opened.st_mtime_ns
                or after.st_ino != opened.st_ino
            ):
                raise ArtifactVerificationError("artifact changed during verification")
            return hmac.compare_digest(digest.hexdigest(), candidate.artifact_digest)
        finally:
            os.close(descriptor)
