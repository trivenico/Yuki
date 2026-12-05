"""Immutable, bounded execution intent supplied to the gate-first runner.

This is declarative authorization input only. It does not grant permission by
itself; the task lease, owner binding, approval and sandbox policy are checked
by the execution pipeline.
"""
from __future__ import annotations

from dataclasses import dataclass
import re


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_CAPABILITY = re.compile(r"[a-z][a-z0-9_.:-]{0,63}\Z")


@dataclass(frozen=True, slots=True)
class ExecutionBudget:
    """Upper bounds requested by one agent execution specification."""

    max_runtime_seconds: int
    max_memory_mb: int

    def __post_init__(self) -> None:
        if type(self.max_runtime_seconds) is not int or not 1 <= self.max_runtime_seconds <= 86_400:
            raise ValueError("max_runtime_seconds must be between 1 and 86400")
        if type(self.max_memory_mb) is not int or not 16 <= self.max_memory_mb <= 1_048_576:
            raise ValueError("max_memory_mb must be between 16 and 1048576")


@dataclass(frozen=True, slots=True)
class AgentExecutionSpec:
    """Immutable role, instruction, capability and resource declaration."""

    spec_id: str
    role: str
    instructions: str
    capabilities: tuple[str, ...]
    budget: ExecutionBudget

    def __post_init__(self) -> None:
        if not isinstance(self.spec_id, str) or not _ID.fullmatch(self.spec_id):
            raise ValueError("spec_id must be a bounded identifier")
        if not isinstance(self.role, str) or not self.role.strip() or len(self.role) > 80:
            raise ValueError("role must be non-empty bounded text")
        if not isinstance(self.instructions, str) or not self.instructions.strip() or len(self.instructions) > 16_384:
            raise ValueError("instructions must be non-empty bounded text")
        if not isinstance(self.capabilities, tuple) or len(self.capabilities) > 64:
            raise ValueError("capabilities must be a bounded tuple")
        if any(not isinstance(item, str) or not _CAPABILITY.fullmatch(item) for item in self.capabilities):
            raise ValueError("capabilities contain an invalid capability")
        if len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError("capabilities must be unique")
        if not isinstance(self.budget, ExecutionBudget):
            raise TypeError("budget must be an ExecutionBudget")
