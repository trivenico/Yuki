"""Disabled legacy direct-Docker runner.

Coding workloads must use the gate-first execution boundary. This module keeps
its request/result contracts for callers during migration, but deliberately
does not launch Docker because it cannot establish trusted host isolation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

from core.sandbox_policy import SandboxPolicy


class SandboxExecutionError(RuntimeError):
    """Execution was refused or the sandbox runtime could not be started."""


@dataclass(frozen=True)
class SandboxExecutionRequest:
    """Exact execution intent a trusted approval system would authorize."""

    image: str
    workspace: str
    command: tuple[str, ...]
    timeout_seconds: int
    memory_mb: int
    cpu_millis: int
    max_output_bytes: int


@dataclass(frozen=True)
class SandboxExecutionResult:
    returncode: int
    output: str
    timed_out: bool
    output_truncated: bool
    duration_seconds: float


def run_sandboxed_task(
    policy: SandboxPolicy,
    *,
    image: str,
    workspace: str,
    command: Sequence[str],
    approve: Callable[[SandboxExecutionRequest], bool],
) -> SandboxExecutionResult:
    """Refuse legacy execution until it is migrated to gate-first isolation.

    Approval and restrictive Docker flags are not a substitute for trusted
    host preflight, runtime attestation, and daemon-verified lifecycle control.
    This function intentionally performs no Docker or subprocess operation.
    """
    if not callable(approve):
        raise SandboxExecutionError("a trusted per-run approval callback is required")
    raise SandboxExecutionError(
        "legacy Docker execution is disabled; use the gate-first executor after host preflight"
    )
