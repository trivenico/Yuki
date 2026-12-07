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
from core.task_invocation_guard import TaskInvocationPolicy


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



class CompositeTaskToolProtocol(StructuredToolProtocol):
    """Route task-scoped local and MCP calls through their separate guards."""
    def __init__(self, local_protocol, local_tool_names, remote_sessions=()):
        if not isinstance(remote_sessions, (tuple, list)) or len(remote_sessions) > 16:
            raise ValueError("remote_sessions must be a bounded sequence.")
        self._local = local_protocol
        self._local_names = frozenset(local_tool_names)
        self._remote_by_name = {}
        for session in remote_sessions:
            if not callable(getattr(session, "dispatch", None)):
                raise TypeError("remote session must provide dispatch.")
            if not callable(getattr(session, "filter_tool_definitions", None)):
                raise TypeError("remote session must provide filter_tool_definitions.")
            for name in session.available_tool_names:
                if name in self._local_names or name in self._remote_by_name:
                    raise ValueError("duplicate task Toolbox tool name.")
                self._remote_by_name[name] = session

    @staticmethod
    def _envelope(call):
        import json
        return json.dumps({"tool_calls": [{
            "id": call.call_id, "name": call.name, "arguments": dict(call.arguments)
        }]}, ensure_ascii=False, separators=(",", ":"))

    def dispatch(self, response):
        from core.structured_tool_protocol import parse_tool_calls, ToolProtocolError
        calls = parse_tool_calls(response)
        for call in calls:
            if call.name not in self._local_names and call.name not in self._remote_by_name:
                raise ToolProtocolError("tool call is not registered in this task Toolbox.")
        results = []
        for call in calls:
            envelope = self._envelope(call)
            if call.name in self._local_names:
                result = self._local.dispatch(envelope)[0]
            else:
                result = self._remote_by_name[call.name].dispatch(envelope)[0]
            results.append(result)
        return tuple(results)

    @staticmethod
    def format_results(results):
        from core.structured_tool_protocol import StructuredToolProtocol
        return StructuredToolProtocol.format_results(results)


class TaskToolboxSession:
    """A task-scoped local tool protocol that cannot expand trusted permissions."""

    def __init__(
        self,
        harness: TaskHarness,
        registry: ToolboxRegistry,
        *,
        trusted_policy: Any,
        invocation_guard: Callable[[], bool] | None = None,
        audit: Callable[[str, str], None] | None = None,
        max_argument_chars: int = 20_000,
        max_result_chars: int = 4_000,
        mcp_sessions=(),
    ):
        if not isinstance(harness, TaskHarness):
            raise TypeError("harness must be a TaskHarness.")
        if not isinstance(registry, ToolboxRegistry):
            raise TypeError("registry must be a ToolboxRegistry.")
        if not callable(getattr(trusted_policy, "authorize_tool", None)):
            raise TypeError("trusted_policy must provide authorize_tool(name).")
        if invocation_guard is not None and not callable(invocation_guard):
            raise TypeError("invocation_guard must be callable when provided.")
        # A supplied task lease fence is composed with the trusted policy; it
        # can only narrow access and is checked immediately before each local
        # side effect by GuardedToolRuntime.
        effective_policy = (
            TaskInvocationPolicy(invocation_guard, trusted_policy)
            if invocation_guard is not None else trusted_policy
        )
        handlers = registry.resolve(harness.tool_scope)
        self.harness = harness
        self.local_tool_names = tuple(sorted(handlers))
        self.available_tool_names = self.local_tool_names
        self.invocation_guard = invocation_guard
        self.policy = TaskScopedToolPolicy(harness, effective_policy)
        self.runtime = GuardedToolRuntime(
            handlers,
            self.policy,
            audit=audit,
            max_argument_chars=max_argument_chars,
            max_result_chars=max_result_chars,
        )
        if not isinstance(mcp_sessions, (tuple, list)):
            raise TypeError("mcp_sessions must be a tuple or list.")
        self._mcp_sessions = tuple(mcp_sessions)
        for session in self._mcp_sessions:
            if getattr(session, "harness", None) != harness:
                raise ValueError("remote MCP session must use the same task harness.")
            if invocation_guard is not None and getattr(session, "_invocation_guard", None) is not invocation_guard:
                raise ValueError("remote MCP session must use the same task invocation guard.")
        local_protocol = StructuredToolProtocol(self.runtime)
        if self._mcp_sessions:
            remote_names = {
                name for session in self._mcp_sessions
                for name in session.available_tool_names
            }
            self.available_tool_names = tuple(sorted(set(self.local_tool_names) | remote_names))
        self.protocol = (
            CompositeTaskToolProtocol(local_protocol, self.local_tool_names, self._mcp_sessions)
            if self._mcp_sessions else local_protocol
        )

    def filter_tool_definitions(self, definitions):
        """Return schemas for registered tools within the harness's task scope."""
        allowed = frozenset(self.local_tool_names)
        scoped = self.harness.filter_tool_definitions(definitions)
        local = tuple(
            item for item in scoped
            if item["function"]["name"] in allowed
        )
        remote = tuple(
            definition
            for session in self._mcp_sessions
            for definition in session.filter_tool_definitions()
        )
        names = [item["function"]["name"] for item in local + remote]
        if len(names) != len(set(names)):
            raise ValueError("duplicate task Toolbox tool schema.")
        return local + remote
