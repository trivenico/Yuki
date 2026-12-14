"""Guarded dispatch for explicitly registered CLI tools."""
from __future__ import annotations

from typing import Any, Callable

from core.tool_execution_context import ToolExecutionContext


class GuardedToolRuntime:
    def __init__(
        self,
        tools: dict[str, Callable[[str], Any]],
        policy: Any,
        *,
        audit: Callable[[str, str], None] | None = None,
        max_argument_chars: int = 20_000,
        max_result_chars: int = 4_000,
        context_required_tools: set[str] | frozenset[str] | None = None,
        legacy_tools: set[str] | frozenset[str] | None = None,
    ):
        if not isinstance(tools, dict):
            raise TypeError("tools must be a dictionary")
        for name in tools:
            if not isinstance(name, str) or not name or len(name) > 128:
                raise ValueError("tool names must be non-empty strings of at most 128 characters")
        for value, label in (
            (max_argument_chars, "max_argument_chars"),
            (max_result_chars, "max_result_chars"),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 1_000_000:
                raise ValueError(f"{label} must be an integer between 1 and 1000000")
        if not callable(getattr(policy, "authorize_tool", None)):
            raise TypeError("policy must provide authorize_tool(name)")
        if audit is not None and not callable(audit):
            raise TypeError("audit must be callable when provided")
        if context_required_tools is not None and not isinstance(context_required_tools, (set, frozenset)):
            raise TypeError("context_required_tools must be a set or frozenset")
        if legacy_tools is not None and not isinstance(legacy_tools, (set, frozenset)):
            raise TypeError("legacy_tools must be a set or frozenset")
        protected = set(context_required_tools or ())
        legacy = set(legacy_tools or ())
        if protected & legacy:
            raise ValueError("tools cannot be both context-required and legacy")
        if (protected | legacy) - set(tools):
            raise ValueError("tool classification contains an unregistered tool")
        # Direct legacy callers retain the historical contract. Compositions
        # that expose protected capabilities pass both sets explicitly and
        # thereby require a complete, non-overlapping classification.
        if context_required_tools is not None and legacy_tools is not None:
            if protected | legacy != set(tools):
                raise ValueError("every registered tool must be classified")
        else:
            legacy |= set(tools) - protected
        for name, handler in tools.items():
            if name in protected:
                if not callable(getattr(handler, "invoke_with_context", None)):
                    raise TypeError("context-required tools must implement invoke_with_context")
            elif not callable(handler):
                raise TypeError("every registered legacy tool must be callable")
        self._tools = dict(tools)
        self._context_required_tools = frozenset(protected)
        self._legacy_tools = frozenset(legacy)
        self._policy = policy
        self._audit = audit
        self._max_argument_chars = max_argument_chars
        self._max_result_chars = max_result_chars

    @property
    def registered_tool_names(self) -> frozenset[str]:
        """Immutable names of handlers registered in this guarded runtime."""
        return frozenset(self._tools)

    def _record(self, name: str, outcome: str) -> None:
        if self._audit is not None:
            try:
                self._audit("tool:" + name[:128], outcome)
            except Exception:
                # Telemetry failure must not bypass or broaden authorization.
                pass

    def invoke(self, name: str, argument: str = "", *, execution_context: Any = None) -> str:
        if not isinstance(name, str) or not name or len(name) > 128:
            self._record("invalid", "invalid_name")
            return "Invalid tool name."
        if not isinstance(argument, str) or len(argument) > self._max_argument_chars:
            self._record(name, "invalid_argument")
            return "Tool argument is invalid or too long."
        if execution_context is not None and not isinstance(execution_context, ToolExecutionContext):
            self._record(name, "invalid_execution_context")
            return "Tool execution context is invalid."
        if name not in self._tools:
            self._record(name, "not_found")
            return "Unknown tool."
        try:
            # Authorization is a strict boolean contract. Truthy strings,
            # integers, and custom objects must never grant tool execution.
            authorized = self._policy.authorize_tool(name) is True
        except Exception:
            authorized = False
        if not authorized:
            self._record(name, "denied")
            return "Tool blocked by Yuki's local security policy."
        if name in self._context_required_tools and execution_context is None:
            self._record(name, "missing_execution_context")
            return "A trusted execution context is required for this tool."
        try:
            handler = self._tools[name]
            if name in self._context_required_tools:
                result = str(handler.invoke_with_context(argument, execution_context))
            else:
                # Explicitly classified legacy handlers keep their old contract;
                # an ambient request context never upgrades their permissions.
                result = str(handler(argument))
        except Exception:
            self._record(name, "failed")
            return "The tool failed. Check the input and try again."
        if len(result) > self._max_result_chars:
            result = result[: self._max_result_chars] + "… [truncated]"
        self._record(name, "completed")
        return result
