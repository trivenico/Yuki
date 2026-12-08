"""Immutable, validated resource and capability contract for agent execution.

The contract is deliberately independent of execution backends. Executors must
still enforce these requested bounds using their own sandbox/runtime policy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


_SPEC_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_ROLE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
_CAPABILITY_RE = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*){1,7}")


@dataclass(frozen=True)
class ExecutionBudget:
    """Upper bounds requested for one agent execution."""

    max_runtime_seconds: int = 300
    max_memory_mb: int = 512

    def __post_init__(self) -> None:
        for name, value, minimum, maximum in (
            ("max_runtime_seconds", self.max_runtime_seconds, 1, 3600),
            ("max_memory_mb", self.max_memory_mb, 64, 65_536),
        ):
            # bool is an int subclass; accepting it would make policy ambiguous.
            if type(value) is not int:
                raise TypeError(f"{name} must be an integer")
            if not minimum <= value <= maximum:
                raise ValueError(f"{name} is outside the permitted range")


@dataclass(frozen=True)
class AgentExecutionSpec:
    """Immutable instructions, capability allowlist and resource budget."""

    spec_id: str
    role: str
    instructions: str
    capabilities: tuple[str, ...]
    budget: ExecutionBudget

    def __post_init__(self) -> None:
        if type(self.spec_id) is not str or not _SPEC_ID_RE.fullmatch(self.spec_id):
            raise ValueError("spec_id must be a non-empty safe identifier")
        if type(self.role) is not str or not _ROLE_RE.fullmatch(self.role):
            raise ValueError("role must be a non-empty safe identifier")
        if (
            type(self.instructions) is not str
            or not self.instructions.strip()
            or len(self.instructions) > 20_000
        ):
            raise ValueError("instructions must contain 1 to 20000 characters")
        if type(self.capabilities) is not tuple:
            raise TypeError("capabilities must be an immutable tuple")
        if not 1 <= len(self.capabilities) <= 64:
            raise ValueError("capabilities must contain between 1 and 64 entries")
        if any(
            type(capability) is not str
            or not _CAPABILITY_RE.fullmatch(capability)
            for capability in self.capabilities
        ):
            raise ValueError("capabilities contain an invalid capability identifier")
        if len(set(self.capabilities)) != len(self.capabilities):
            raise ValueError("capabilities must not contain duplicates")
        if not isinstance(self.budget, ExecutionBudget):
            raise TypeError("budget must be an ExecutionBudget")
