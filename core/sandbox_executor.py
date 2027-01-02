"""Immutable contracts shared by gate-first sandbox execution and monitoring.

This module defines execution data only. It does not launch processes or claim
that a Docker daemon provides independently verified isolation.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

from core.sandbox_policy import SandboxPolicy


@dataclass(frozen=True)
class SandboxExecutionProfile:
    """Trusted, pre-approved runtime profile for one immutable execution spec."""

    spec_id: str
    image: str
    policy: SandboxPolicy
    command: tuple[str, ...]
    workspace_resolver: Callable[[object], str]

    def __post_init__(self) -> None:
        if type(self.spec_id) is not str or not self.spec_id.strip() or len(self.spec_id) > 200:
            raise ValueError("spec_id must be bounded non-empty text")
        if type(self.image) is not str or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._/:+-]{0,200}@sha256:[0-9a-f]{64}",
            self.image,
        ):
            raise ValueError("image must be pinned by an immutable sha256 digest")
        if not isinstance(self.policy, SandboxPolicy):
            raise TypeError("policy must be a SandboxPolicy")
        self.policy.validate()
        if type(self.command) is not tuple or not self.command or len(self.command) > 64:
            raise ValueError("command must be a non-empty bounded tuple")
        if any(type(arg) is not str or not arg or "\x00" in arg or len(arg) > 4096 for arg in self.command):
            raise ValueError("command arguments must be bounded NUL-free strings")
        if not callable(self.workspace_resolver):
            raise TypeError("workspace_resolver must be callable")


@dataclass(frozen=True)
class SandboxExecutionResult:
    """Bounded result from monitoring one exact gate-first container."""

    exit_code: int
    stdout: bytes
    stderr: bytes
    duration_seconds: float
    timed_out: bool
    output_truncated: bool
    container_id: str
    cancelled: bool = False

    def __post_init__(self) -> None:
        if type(self.exit_code) is not int or not -1 <= self.exit_code <= 255:
            raise ValueError("exit_code must be an integer from -1 to 255")
        if type(self.stdout) is not bytes or type(self.stderr) is not bytes:
            raise TypeError("stdout and stderr must be bytes")
        if (
            isinstance(self.duration_seconds, bool)
            or not isinstance(self.duration_seconds, (int, float))
            or not __import__("math").isfinite(self.duration_seconds)
            or self.duration_seconds < 0
        ):
            raise ValueError("duration_seconds must be a finite non-negative number")
        for field in ("timed_out", "output_truncated", "cancelled"):
            if type(getattr(self, field)) is not bool:
                raise TypeError(f"{field} must be a boolean")
        if type(self.container_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", self.container_id):
            raise ValueError("container_id must be a full lowercase Docker container ID")
        if self.cancelled and self.exit_code != -1:
            raise ValueError("cancelled execution must use exit_code -1")
