"""Immutable contracts shared by sandbox execution orchestration.

This module defines validated request/result values only. It does not launch
processes or claim that a host runtime provides isolation.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Callable

from core.sandbox_policy import SandboxPolicy

_IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:+-]{0,200}@sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class SandboxExecutionProfile:
    """Immutable, digest-pinned workload request for a sandbox backend."""

    spec_id: str
    image: str
    policy: SandboxPolicy
    command: tuple[str, ...]
    workspace_resolver: Callable[[object], str]

    def __post_init__(self) -> None:
        if type(self.spec_id) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", self.spec_id):
            raise ValueError("spec_id must be a bounded identifier")
        if type(self.image) is not str or not _IMAGE_RE.fullmatch(self.image):
            raise ValueError("image must be pinned by an immutable sha256 digest")
        if not isinstance(self.policy, SandboxPolicy):
            raise TypeError("policy must be a SandboxPolicy")
        self.policy.validate()
        if type(self.command) is not tuple or not self.command or len(self.command) > 64:
            raise ValueError("command must be a non-empty immutable tuple")
        if any(type(arg) is not str or not arg or len(arg) > 4096 or "\x00" in arg for arg in self.command):
            raise ValueError("command arguments must be bounded non-empty NUL-free strings")
        if not callable(self.workspace_resolver):
            raise TypeError("workspace_resolver must be callable")


@dataclass(frozen=True)
class SandboxExecutionResult:
    """Bounded terminal process result; it is not a security attestation."""

    exit_code: int
    stdout: bytes
    stderr: bytes
    duration_seconds: float
    timed_out: bool = False
    output_truncated: bool = False
    container_id: str | None = None
    cancelled: bool = False

    def __post_init__(self) -> None:
        if type(self.exit_code) is not int or not -1 <= self.exit_code <= 255:
            raise ValueError("exit_code must be -1 or a process exit code from 0 to 255")
        if type(self.stdout) is not bytes or type(self.stderr) is not bytes:
            raise TypeError("stdout and stderr must be bytes")
        if len(self.stdout) + len(self.stderr) > 16_777_216:
            raise ValueError("captured output exceeds the absolute result ceiling")
        if isinstance(self.duration_seconds, bool) or not isinstance(self.duration_seconds, (int, float)):
            raise TypeError("duration_seconds must be a finite non-negative number")
        if not math.isfinite(self.duration_seconds) or self.duration_seconds < 0:
            raise ValueError("duration_seconds must be a finite non-negative number")
        for name in ("timed_out", "output_truncated", "cancelled"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a boolean")
        if self.container_id is not None and (
            type(self.container_id) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", self.container_id)
        ):
            raise ValueError("container_id must be a full immutable container ID")
