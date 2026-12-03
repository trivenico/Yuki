"""Task-scoped Toolbox sessions over Yuki's guarded local tool runtime.

The registry is an inventory, not a permission grant. Each session exposes only
the intersection of registered handlers and the task harness scope; every call
still passes through the application's trusted policy callback and guarded
runtime. Remote MCP tools retain their separate runtime and approval path.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.task_harness import TaskHarness, TaskScopedToolPolicy


@dataclass(frozen=True)
class ToolboxEntry:
    name: str
    handler: Callable[[str], Any]
    source: str = "local"
    status: str = "enabled"


class ToolboxRegistry:
    """Explicitly registered local tool inventory with fail-closed resolution."""

    def __init__(self, entries: tuple[ToolboxEntry, ...] | list[ToolboxEntry]):
        if not isinstance(entries, (tuple, list)) or len(entries) > 128:
            raise ValueError("entries must be a bounded list or tuple.")
        registry = {}
        for entry in entries:
            if not isinstance(entry, ToolboxEntry):
                raise TypeError("entries must be ToolboxEntry values.")
            if not isinstance(entry.name, str) or not entry.name or len(entry.name) > 128:
                raise ValueError("tool names must be non-empty bounded strings.")
            if entry.name in registry:
                raise ValueError("tool names must be unique.")
            if not callable(entry.handler):
                raise TypeError("tool handlers must be callable.")
            if entry.source != "local" or entry.status != "enabled":
                raise ValueError("only explicitly enabled local tools can enter this registry.")
            registry[entry.name] = entry
        self._entries = registry

    def resolve(self, names: tuple[str, ...]) -> dict[str, Callable[[str], Any]]:
        if not isinstance(names, tuple):
            raise TypeError("requested names must be a tuple.")
        resolved = {}
        for name in names:
            entry = self._entries.get(name)
            if entry is not None:
                resolved[name] = entry.handler
        return resolved

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._entries))


class TaskToolboxSession:
    """A task-scoped local tool protocol that cannot expand trusted permissions."""

    def __init__(
        self,
        harness: TaskHarness,
        registry: ToolboxRegistry,
        *,
        trusted_policy: Any,
        audit: Callable[[str, str], None] | None = None,
        max_argument_chars: int = 20_000,
        max_result_chars: int = 4_000,
    ):
        if not isinstance(harness, TaskHarness):
            raise TypeError("harness must be a TaskHarness.")
        if not isinstance(registry, ToolboxRegistry):
            raise TypeError("registry must be a ToolboxRegistry.")
        if not callable(getattr(trusted_policy, "authorize_tool", None)):
            raise TypeError("trusted_policy must provide authorize_tool(name).")
        handlers = registry.resolve(harness.tool_scope)
        self.harness = harness
        self.available_tool_names = tuple(sorted(handlers))
        self.policy = TaskScopedToolPolicy(harness, trusted_policy)
        self.runtime = GuardedToolRuntime(
            handlers,
            self.policy,
            audit=audit,
            max_argument_chars=max_argument_chars,
            max_result_chars=max_result_chars,
        )
        self.protocol = StructuredToolProtocol(self.runtime)

    def filter_tool_definitions(self, definitions):
        """Return schemas for registered tools within the harness's task scope."""
        allowed = frozenset(self.available_tool_names)
        scoped = self.harness.filter_tool_definitions(definitions)
        return tuple(
            item for item in scoped
            if item["function"]["name"] in allowed
        )
