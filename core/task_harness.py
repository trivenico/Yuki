"""Immutable task-scoped execution harness contracts.

A TaskHarness describes the execution envelope for one delegated task. Its tool
scope is an upper bound, never an authorization grant: TaskScopedToolPolicy
intersects that scope with the trusted policy supplied by the application.
Adaptive updates are limited to explicitly approved, non-security components.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Mapping


_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_ADAPTABLE_COMPONENTS = frozenset({
    "system_prompt",
    "tool_guidance",
    "skills",
    "worker_plan",
})


def _identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError(f"{field} must be a bounded identifier.")
    return value


@dataclass(frozen=True, order=True)
class HarnessComponentRef:
    """Immutable reference to a separately stored, content-addressed component."""

    name: str
    version: str
    digest: str

    def __post_init__(self) -> None:
        _identifier(self.name, "component name")
        _identifier(self.version, "component version")
        if not isinstance(self.digest, str) or not _DIGEST.fullmatch(self.digest):
            raise ValueError("component digest must be a lowercase SHA-256 hex digest.")


@dataclass(frozen=True)
class TaskBudget:
    """Hard upper bounds supplied by the trusted task scheduler."""

    max_model_turns: int = 8
    max_tool_calls: int = 20
    max_duration_seconds: int = 120
    max_tokens: int | None = None

    def __post_init__(self) -> None:
        for field, value, maximum in (
            ("max_model_turns", self.max_model_turns, 100),
            ("max_tool_calls", self.max_tool_calls, 500),
            ("max_duration_seconds", self.max_duration_seconds, 3600),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{field} must be an integer between 1 and {maximum}.")
        if self.max_tokens is not None and (
            type(self.max_tokens) is not int or not 1 <= self.max_tokens <= 100_000_000
        ):
            raise ValueError("max_tokens must be a positive bounded integer when provided.")


@dataclass(frozen=True)
class TaskHarness:
    """Versioned task configuration with a fixed, non-escalating security envelope.

    The harness contains references rather than executable prompts/scripts.
    Permission, approval, sandbox, tenant, and secret policies are intentionally
    absent from the adaptation surface and remain owned by trusted runtimes.
    """

    task_id: str
    goal: str
    domain: str
    base_harness_id: str
    component_refs: tuple[HarnessComponentRef, ...]
    tool_scope: tuple[str, ...]
    verifier_ids: tuple[str, ...]
    budget: TaskBudget = TaskBudget()
    adaptable_components: frozenset[str] = frozenset({
        "system_prompt", "tool_guidance", "skills", "worker_plan"
    })
    schema_version: int = 1

    def __post_init__(self) -> None:
        _identifier(self.task_id, "task_id")
        _identifier(self.domain, "domain")
        _identifier(self.base_harness_id, "base_harness_id")
        if not isinstance(self.goal, str) or not self.goal.strip() or len(self.goal) > 20_000:
            raise ValueError("goal must be non-empty text of at most 20000 characters.")
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("unsupported TaskHarness schema_version.")
        if not isinstance(self.budget, TaskBudget):
            raise TypeError("budget must be a TaskBudget.")
        if not isinstance(self.component_refs, tuple) or any(
            not isinstance(item, HarnessComponentRef) for item in self.component_refs
        ):
            raise TypeError("component_refs must be a tuple of HarnessComponentRef values.")
        component_names = [item.name for item in self.component_refs]
        if len(component_names) != len(set(component_names)):
            raise ValueError("component reference names must be unique.")
        if not isinstance(self.tool_scope, tuple) or len(self.tool_scope) > 64:
            raise ValueError("tool_scope must be a tuple of at most 64 tool names.")
        for name in self.tool_scope:
            _identifier(name, "tool name")
        if len(self.tool_scope) != len(set(self.tool_scope)):
            raise ValueError("tool_scope entries must be unique.")
        if not isinstance(self.verifier_ids, tuple) or len(self.verifier_ids) > 32:
            raise ValueError("verifier_ids must be a tuple of at most 32 identifiers.")
        for verifier_id in self.verifier_ids:
            _identifier(verifier_id, "verifier id")
        if len(self.verifier_ids) != len(set(self.verifier_ids)):
            raise ValueError("verifier_ids entries must be unique.")
        if not isinstance(self.adaptable_components, frozenset):
            raise TypeError("adaptable_components must be a frozenset.")
        if not self.adaptable_components.issubset(_ADAPTABLE_COMPONENTS):
            raise ValueError("adaptation includes a protected or unsupported component.")

    def adapted(self, updates: Mapping[str, HarnessComponentRef]) -> "TaskHarness":
        """Return a successor harness with only approved component references changed."""
        if not isinstance(updates, Mapping) or not updates:
            raise ValueError("updates must be a non-empty component reference mapping.")
        current = {item.name: item for item in self.component_refs}
        for name, component in updates.items():
            if name not in self.adaptable_components:
                raise PermissionError(f"component is not adaptable: {name}")
            if not isinstance(component, HarnessComponentRef) or component.name != name:
                raise ValueError("each update must be a matching HarnessComponentRef.")
            current[name] = component
        return replace(
            self,
            component_refs=tuple(sorted(current.values(), key=lambda item: item.name)),
        )

    def filter_tool_definitions(
        self, definitions: tuple[dict[str, Any], ...] | list[dict[str, Any]]
    ) -> tuple[dict[str, Any], ...]:
        """Expose only tool schemas inside this harness scope; never grants access."""
        if not isinstance(definitions, (tuple, list)) or len(definitions) > 128:
            raise ValueError("tool definitions must be a bounded list or tuple.")
        filtered = []
        seen = set()
        for definition in definitions:
            if not isinstance(definition, dict):
                raise ValueError("each tool definition must be an object.")
            function = definition.get("function")
            if not isinstance(function, dict):
                raise ValueError("tool definition must contain a function object.")
            name = function.get("name")
            if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
                raise ValueError("tool definition has an invalid function name.")
            if name in seen:
                raise ValueError("tool definitions must not contain duplicate names.")
            seen.add(name)
            if name in self.tool_scope:
                # Copy the envelope to prevent callers from mutating the source
                # definitions through the returned collection.
                filtered.append({
                    key: ({**value} if isinstance(value, dict) else value)
                    for key, value in definition.items()
                })
        return tuple(filtered)


class TaskScopedToolPolicy:
    """Intersect task scope with the trusted policy; never authorize by scope alone."""

    def __init__(self, harness: TaskHarness, trusted_policy: Any):
        if not isinstance(harness, TaskHarness):
            raise TypeError("harness must be a TaskHarness.")
        if not callable(getattr(trusted_policy, "authorize_tool", None)):
            raise TypeError("trusted_policy must provide authorize_tool(name).")
        self._allowed = frozenset(harness.tool_scope)
        self._trusted_policy = trusted_policy

    def authorize_tool(self, name: str) -> bool:
        if not isinstance(name, str) or name not in self._allowed:
            return False
        try:
            return self._trusted_policy.authorize_tool(name) is True
        except Exception:
            return False
