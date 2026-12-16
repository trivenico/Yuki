"""Read-only, bounded verification of skill proposal artifacts and evidence.

Only files beneath an explicitly configured evidence root are accepted. The
verifier reads bytes and computes SHA-256; it never imports, parses, executes,
installs, or activates candidate code.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
from typing import Any

from core.skill_improvement_proposals import SkillProposalError

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_ARTIFACT_BYTES = 2 * 1024 * 1024
_MAX_EVIDENCE_BYTES = 16 * 1024 * 1024
_MAX_RELATIVE_PATH = 512


class SkillProposalEvidenceError(ValueError):
    """Evidence is missing, unsafe, oversized, or does not match its digest."""


class SkillProposalEvidenceVerifier:
    """Verify file digests under one operator-configured, non-symlink root."""

    def __init__(self, evidence_root: str | Path):
        root = Path(evidence_root).expanduser()
        if root.is_symlink():
            raise SkillProposalEvidenceError("evidence_root_must_not_be_symlink")
        try:
            resolved = root.resolve(strict=True)
        except OSError as exc:
            raise SkillProposalEvidenceError("evidence_root_unavailable") from exc
        if not resolved.is_dir():
            raise SkillProposalEvidenceError("evidence_root_must_be_directory")
        self.root = resolved

    def _read(self, relative_path: str, *, max_bytes: int) -> bytes:
        if (not isinstance(relative_path, str) or not relative_path
                or len(relative_path) > _MAX_RELATIVE_PATH or "\\" in relative_path):
            raise SkillProposalEvidenceError("relative_path_invalid")
        candidate = Path(relative_path)
        if candidate.is_absolute() or any(part in {"", ".", ".."} for part in candidate.parts):
            raise SkillProposalEvidenceError("relative_path_must_not_traverse")
        current = self.root
        for part in candidate.parts:
            current = current / part
            try:
                info = current.lstat()
            except OSError as exc:
                raise SkillProposalEvidenceError("evidence_file_unavailable") from exc
            if stat.S_ISLNK(info.st_mode):
                raise SkillProposalEvidenceError("symlink_evidence_path_rejected")
        try:
            resolved = current.resolve(strict=True)
            resolved.relative_to(self.root)
            info = resolved.stat()
            if not stat.S_ISREG(info.st_mode):
                raise SkillProposalEvidenceError("evidence_must_be_regular_file")
            if info.st_size > max_bytes:
                raise SkillProposalEvidenceError("evidence_file_too_large")
            # O_NOFOLLOW closes the final-component symlink race where supported.
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(str(resolved), flags)
            try:
                opened = os.fstat(descriptor)
                if not stat.S_ISREG(opened.st_mode) or opened.st_size > max_bytes:
                    raise SkillProposalEvidenceError("evidence_file_changed_during_open")
                chunks = []
                total = 0
                while True:
                    chunk = os.read(descriptor, min(65536, max_bytes + 1 - total))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise SkillProposalEvidenceError("evidence_file_too_large")
                    chunks.append(chunk)
                return b"".join(chunks)
            finally:
                os.close(descriptor)
        except SkillProposalEvidenceError:
            raise
        except (OSError, ValueError) as exc:
            raise SkillProposalEvidenceError("evidence_file_unavailable_or_unsafe") from exc

    def verify_artifact(self, relative_path: str) -> str:
        """Return SHA-256 for a bounded proposed artifact without executing it."""
        data = self._read(relative_path, max_bytes=_MAX_ARTIFACT_BYTES)
        return hashlib.sha256(data).hexdigest()

    def verify_evidence(self, *, kind: str, relative_path: str) -> dict[str, str]:
        """Return the metadata-only evidence record expected by the proposal ledger."""
        from core.skill_improvement_proposals import _EVIDENCE_KINDS
        if not isinstance(kind, str) or kind not in _EVIDENCE_KINDS:
            raise SkillProposalError("evidence_kind_invalid")
        data = self._read(relative_path, max_bytes=_MAX_EVIDENCE_BYTES)
        return {"kind": kind, "sha256": hashlib.sha256(data).hexdigest()}
