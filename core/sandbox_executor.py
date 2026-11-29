"""Immutable contracts shared by sandbox execution backends.

These value objects describe an execution profile and its bounded result. They
do not launch processes or claim that a runtime provides isolation.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Callable

from core.sandbox_policy import SandboxPolicy


_IMAGE_DIGEST = re.compile(r"[^@\s]+@sha256:[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class SandboxExecutionProfile:
    """A pinned image, validated policy and fixed command/workspace resolver."""

    spec_id: str
    image: str
    policy: SandboxPolicy
    command: tuple[str, ...]
    workspace_resolver: Callable[[object], str]

    def __post_init__(self) -> None:
        if type(self.spec_id) is not str or not self.spec_id or len(self.spec_id) > 128:
            raise ValueError("spec_id must be non-empty bounded text")
        if type(self.image) is not str or not _IMAGE_DIGEST.fullmatch(self.image):
            raise ValueError("image must use an immutable sha256 digest")
        if not isinstance(self.policy, SandboxPolicy):
            raise TypeError("policy must be a SandboxPolicy")
        self.policy.validate()
        if type(self.command) is not tuple or not self.command or len(self.command) > 128:
            raise ValueError("command must be a non-empty bounded tuple")
        if any(
            type(part) is not str or not part or len(part) > 4096 or "\x00" in part
            for part in self.command
        ):
            raise ValueError("command contains an invalid argument")
        if not callable(self.workspace_resolver):
            raise TypeError("workspace_resolver must be callable")


@dataclass(frozen=True, slots=True)
class SandboxExecutionResult:
    """Bounded outcome reported by a sandbox backend."""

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
            raise ValueError("exit_code must be between -1 and 255")
        if type(self.stdout) is not bytes or type(self.stderr) is not bytes:
            raise TypeError("stdout and stderr must be bytes")
        if len(self.stdout) + len(self.stderr) > 16_777_216:
            raise ValueError("combined output exceeds the absolute result bound")
        if (
            isinstance(self.duration_seconds, bool)
            or not isinstance(self.duration_seconds, (int, float))
            or not math.isfinite(self.duration_seconds)
            or self.duration_seconds < 0
        ):
            raise ValueError("duration_seconds must be a non-negative number")
        for name in ("timed_out", "output_truncated", "cancelled"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a boolean")
        if self.container_id is not None and (
            type(self.container_id) is not str
            or not re.fullmatch(r"[0-9a-f]{64}", self.container_id)
        ):
            raise ValueError("container_id must be a full container ID")
