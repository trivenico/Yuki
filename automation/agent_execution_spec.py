"""Versioned declarative contracts for bounded specialist-agent tasks.

An execution spec describes intent and limits. It never grants authority,
selects a provider, executes code, or bypasses the runtime authorization layer.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re
from types import MappingProxyType
from typing import Any, Mapping

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_.:-]{0,79}$")
_MAX_SPEC_BYTES = 16 * 1024
_MAX_DEPENDENCIES = 32
_MAX_CAPABILITIES = 32
_MAX_INSTRUCTIONS = 4_000
_MAX_SCHEMA_BYTES = 4 * 1024
_ALLOWED_OUTPUTS = frozenset({"text", "json", "markdown", "file_reference"})
_ALLOWED_RETRY_POLICIES = frozenset({"manual_only", "idempotent_only"})
_ALLOWED_APPROVAL_POLICIES = frozenset({"required", "per_action", "not_requested"})


def _freeze_json(value: Any, *, depth: int = 0) -> Any:
    if depth > 16:
        raise ValueError("input_contract_nesting_exceeded")
    if isinstance(value, Mapping):
        if len(value) > 32 or any(not isinstance(key, str) for key in value):
            raise ValueError("input_contract_object_invalid")
        return MappingProxyType({
            key: _freeze_json(item, depth=depth + 1)
            for key, item in value.items()
        })
    if isinstance(value, (list, tuple)):
        if len(value) > 128:
            raise ValueError("input_contract_array_too_large")
        return tuple(_freeze_json(item, depth=depth + 1) for item in value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ValueError("input_contract_must_contain_finite_json_values")


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _bounded_json_object(value: Any, field: str, limit: int) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or len(value) > 32:
        raise ValueError(f"{field}_must_be_bounded_object")
    frozen = _freeze_json(value)
    try:
        encoded = json.dumps(
            _thaw_json(frozen), ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{field}_must_be_finite_json") from exc
    if len(encoded.encode("utf-8")) > limit:
        raise ValueError(f"{field}_exceeds_byte_limit")
    return frozen


@dataclass(frozen=True, slots=True)
class ExecutionBudget:
    """Requested hard ceilings; the runtime must independently enforce them."""

    max_runtime_seconds: int = 300
    max_memory_mb: int = 512
    max_tokens: int = 8_000
    max_steps: int = 20

    def __post_init__(self) -> None:
        limits = {
            "max_runtime_seconds": (1, 86_400),
            "max_memory_mb": (16, 65_536),
            "max_tokens": (1, 1_000_000),
            "max_steps": (1, 20),
        }
        for field, (minimum, maximum) in limits.items():
            value = getattr(self, field)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{field}_out_of_range")


@dataclass(frozen=True, slots=True)
class AgentExecutionSpec:
    """Immutable, versioned contract for one bounded agent role."""

    spec_id: str
    role: str
    instructions: str
    capabilities: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    input_contract: Mapping[str, Any] | None = None
    output_types: tuple[str, ...] = ("text",)
    approval_policy: str = "required"
    retry_policy: str = "manual_only"
    budget: ExecutionBudget = ExecutionBudget()
    version: int = 1

    def __post_init__(self) -> None:
        for field, value in (("spec_id", self.spec_id), ("role", self.role)):
            if not isinstance(value, str) or not _ID.fullmatch(value):
                raise ValueError(f"{field}_invalid")
        if (not isinstance(self.instructions, str) or not self.instructions.strip()
                or len(self.instructions) > _MAX_INSTRUCTIONS or "\x00" in self.instructions):
            raise ValueError("instructions_invalid")
        if type(self.version) is not int or not 1 <= self.version <= 1_000_000:
            raise ValueError("version_out_of_range")
        if not isinstance(self.budget, ExecutionBudget):
            raise TypeError("budget_must_be_execution_budget")

        for field, values, maximum in (
            ("capabilities", self.capabilities, _MAX_CAPABILITIES),
            ("dependencies", self.dependencies, _MAX_DEPENDENCIES),
            ("output_types", self.output_types, len(_ALLOWED_OUTPUTS)),
        ):
            if not isinstance(values, tuple) or len(values) > maximum:
                raise ValueError(f"{field}_must_be_bounded_tuple")
            if any(not isinstance(item, str) for item in values):
                raise ValueError(f"{field}_entries_must_be_strings")
            if len(set(values)) != len(values):
                raise ValueError(f"{field}_duplicates_not_allowed")

        if any(not _CAPABILITY.fullmatch(item) for item in self.capabilities):
            raise ValueError("capability_identifier_invalid")
        if any(not _ID.fullmatch(item) for item in self.dependencies):
            raise ValueError("dependency_identifier_invalid")
        if self.spec_id in self.dependencies:
            raise ValueError("self_dependency_not_allowed")
        if not self.output_types or any(item not in _ALLOWED_OUTPUTS for item in self.output_types):
            raise ValueError("output_type_unsupported")
        if self.approval_policy not in _ALLOWED_APPROVAL_POLICIES:
            raise ValueError("approval_policy_unsupported")
        if self.retry_policy not in _ALLOWED_RETRY_POLICIES:
            raise ValueError("retry_policy_unsupported")
        if self.input_contract is not None:
            object.__setattr__(
                self, "input_contract",
                _bounded_json_object(self.input_contract, "input_contract", _MAX_SCHEMA_BYTES),
            )

    def to_dict(self) -> dict[str, Any]:
        """Return a canonical JSON-compatible representation."""
        value = {
            "version": self.version,
            "spec_id": self.spec_id,
            "role": self.role,
            "instructions": self.instructions,
            "capabilities": list(self.capabilities),
            "dependencies": list(self.dependencies),
            "input_contract": _thaw_json(self.input_contract) if self.input_contract is not None else None,
            "output_types": list(self.output_types),
            "approval_policy": self.approval_policy,
            "retry_policy": self.retry_policy,
            "budget": {
                "max_runtime_seconds": self.budget.max_runtime_seconds,
                "max_memory_mb": self.budget.max_memory_mb,
                "max_tokens": self.budget.max_tokens,
                "max_steps": self.budget.max_steps,
            },
        }
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        if len(encoded.encode("utf-8")) > _MAX_SPEC_BYTES:
            raise ValueError("execution_spec_exceeds_byte_limit")
        return value

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AgentExecutionSpec":
        if not isinstance(value, Mapping):
            raise TypeError("execution_spec_must_be_object")
        allowed = {
            "version", "spec_id", "role", "instructions", "capabilities",
            "dependencies", "input_contract", "output_types", "approval_policy",
            "retry_policy", "budget",
        }
        if set(value) - allowed:
            raise ValueError("execution_spec_has_unknown_fields")

        def tuple_field(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
            raw = value.get(name, default)
            if not isinstance(raw, (list, tuple)) or any(not isinstance(item, str) for item in raw):
                raise ValueError(f"{name}_must_be_string_array")
            if len(raw) > 32:
                raise ValueError(f"{name}_too_many_entries")
            return tuple(raw)

        budget_data = value.get("budget", {})
        budget_fields = {
            "max_runtime_seconds", "max_memory_mb", "max_tokens", "max_steps",
        }
        if not isinstance(budget_data, Mapping) or set(budget_data) - budget_fields:
            raise ValueError("budget_fields_invalid")
        spec = cls(
            spec_id=value.get("spec_id"),
            role=value.get("role"),
            instructions=value.get("instructions"),
            capabilities=tuple_field("capabilities", ()),
            dependencies=tuple_field("dependencies", ()),
            input_contract=value.get("input_contract"),
            output_types=tuple_field("output_types", ("text",)),
            approval_policy=value.get("approval_policy", "required"),
            retry_policy=value.get("retry_policy", "manual_only"),
            budget=ExecutionBudget(**dict(budget_data)),
            version=value.get("version", 1),
        )
        spec.to_dict()
        return spec


def validate_execution_graph(specs: tuple[AgentExecutionSpec, ...]) -> tuple[str, ...]:
    """Validate references and cycles; return deterministic topological order."""
    if not isinstance(specs, tuple) or not 1 <= len(specs) <= 64:
        raise ValueError("execution_graph_must_contain_1_to_64_specs")
    by_id: dict[str, AgentExecutionSpec] = {}
    for spec in specs:
        if not isinstance(spec, AgentExecutionSpec):
            raise TypeError("execution_graph_entry_invalid")
        if spec.spec_id in by_id:
            raise ValueError("execution_spec_ids_must_be_unique")
        by_id[spec.spec_id] = spec
    for spec in specs:
        if set(spec.dependencies) - set(by_id):
            raise ValueError("execution_graph_dependency_missing")

    visiting: set[str] = set()
    visited: set[str] = set()
    ordered: list[str] = []

    def visit(spec_id: str) -> None:
        if spec_id in visiting:
            raise ValueError("execution_graph_cycle_detected")
        if spec_id in visited:
            return
        visiting.add(spec_id)
        for dependency in sorted(by_id[spec_id].dependencies):
            visit(dependency)
        visiting.remove(spec_id)
        visited.add(spec_id)
        ordered.append(spec_id)

    for spec_id in sorted(by_id):
        visit(spec_id)
    return tuple(ordered)
