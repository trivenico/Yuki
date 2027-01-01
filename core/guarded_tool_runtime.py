"""Guarded dispatch for explicitly registered CLI tools."""
from __future__ import annotations

from typing import Any, Callable


class ToolDispatchCancelled(RuntimeError):
    """A cancellation/revocation check stopped a tool before its side effect."""


class GuardedToolRuntime:
    def __init__(
        self,
        tools: dict[str, Callable[[str], Any]],
        policy: Any,
        *,
        audit: Callable[[str, str], None] | None = None,
        require_audit: bool = False,
        max_argument_chars: int = 20_000,
        max_result_chars: int = 4_000,
    ):
        if not isinstance(tools, dict):
            raise TypeError("tools must be a dictionary")
        for name, handler in tools.items():
            if not isinstance(name, str) or not name or len(name) > 128:
                raise ValueError("tool names must be non-empty strings of at most 128 characters")
            if not callable(handler):
                raise TypeError("every registered tool must be callable")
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
        if not isinstance(require_audit, bool):
            raise TypeError("require_audit must be a boolean")
        if require_audit and audit is None:
            raise ValueError("require_audit=True requires an audit callback")
        self._tools = dict(tools)
        self._policy = policy
        self._audit = audit
        self._require_audit = require_audit
        self._max_argument_chars = max_argument_chars
        self._max_result_chars = max_result_chars

    @property
    def tool_names(self) -> frozenset[str]:
        """Return the immutable names of tools registered in this runtime."""
        return frozenset(self._tools)

    def _record(self, name: str, outcome: str) -> bool:
        if self._audit is None:
            return not self._require_audit
        try:
            # Some durable audit sinks report persistence failure with an
            # explicit False instead of raising. Treat that as failure in strict
            # mode; preserve compatibility with legacy callbacks returning None.
            return self._audit("tool:" + name[:128], outcome) is not False
        except Exception:
            return False

    def _uncertain_audit_failure(self) -> str:
        return (
            "Tool outcome is uncertain because the required audit record could not "
            "be written. Inspect the operation before retrying."
        )

    def invoke(self, name: str, argument: str = "", *, before_dispatch=None) -> str:
        if not isinstance(name, str) or not name or len(name) > 128:
            self._record("invalid", "invalid_name")
            return "Invalid tool name."
        if not isinstance(argument, str) or len(argument) > self._max_argument_chars:
            self._record(name, "invalid_argument")
            return "Tool argument is invalid or too long."
        if before_dispatch is not None and not callable(before_dispatch):
            raise TypeError("before_dispatch must be callable when provided")
        if name not in self._tools:
            self._record(name, "not_found")
            return "Unknown tool."
        try:
            authorized = self._policy.authorize_tool(name)
        except Exception:
            authorized = False
        if authorized is not True:
            self._record(name, "denied")
            return "Tool blocked by Yuki's local security policy."
        # Authorization may wait for owner confirmation. Re-check cancellation
        # after that boundary and immediately before recording/performing effects.
        if before_dispatch is not None:
            try:
                if before_dispatch():
                    self._record(name, "cancelled_before_dispatch")
                    raise ToolDispatchCancelled("tool dispatch cancelled before side effect")
            except ToolDispatchCancelled:
                raise
            except Exception as exc:
                self._record(name, "dispatch_guard_failed")
                raise ToolDispatchCancelled("tool dispatch guard failed closed") from exc
        if self._require_audit and not self._record(name, "dispatch_authorized"):
            return "Tool blocked because the required audit record could not be written."
        try:
            result = str(self._tools[name](argument))
        except Exception:
            if not self._record(name, "failed") and self._require_audit:
                return self._uncertain_audit_failure()
            return "The tool failed. Check the input and try again."
        if len(result) > self._max_result_chars:
            result = result[: self._max_result_chars] + "… [truncated]"
        if not self._record(name, "completed") and self._require_audit:
            return self._uncertain_audit_failure()
        return result
