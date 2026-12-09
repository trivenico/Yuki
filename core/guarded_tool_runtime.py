"""Guarded dispatch for explicitly registered CLI tools."""
from __future__ import annotations

from typing import Any, Callable


class IdempotentToolHandler:
    """Adapter for handlers that durably deduplicate calls by key."""
    supports_idempotency = True

    def __init__(self, handler: Callable[[str, str], Any]):
        if not callable(handler):
            raise TypeError("handler must be callable")
        self._handler = handler

    def invoke_idempotent(self, argument: str, *, idempotency_key: str) -> Any:
        return self._handler(argument, idempotency_key)


class GuardedToolRuntime:
    def __init__(
        self,
        tools: dict[str, Callable[[str], Any]],
        policy: Any,
        *,
        audit: Callable[[str, str], None] | None = None,
        max_argument_chars: int = 20_000,
        max_result_chars: int = 4_000,
    ):
        if not isinstance(tools, dict):
            raise TypeError("tools must be a dictionary")
        for name, handler in tools.items():
            if not isinstance(name, str) or not name or len(name) > 128:
                raise ValueError("tool names must be non-empty strings of at most 128 characters")
            idempotent_method = callable(getattr(handler, "invoke_idempotent", None))
            if getattr(handler, "supports_idempotency", False) is True and not idempotent_method:
                raise TypeError("idempotent tools must implement invoke_idempotent")
            if not callable(handler) and not idempotent_method:
                raise TypeError("every registered tool must be callable or implement invoke_idempotent")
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
        self._tools = dict(tools)
        self._policy = policy
        self._audit = audit
        self._max_argument_chars = max_argument_chars
        self._max_result_chars = max_result_chars

    def has_registered_tool(self, name: str) -> bool:
        """Return registry membership without invoking or authorizing a handler."""
        return isinstance(name, str) and name in self._tools

    def tool_supports_idempotency(self, name: str) -> bool:
        """Return capability from the trusted registration, never caller input."""
        handler = self._tools.get(name)
        if handler is None:
            return False
        return (getattr(handler, "supports_idempotency", False) is True
                or callable(getattr(handler, "invoke_idempotent", None)))

    def _record(self, name: str, outcome: str) -> None:
        if self._audit is not None:
            try:
                self._audit("tool:" + name[:128], outcome)
            except Exception:
                # Telemetry failure must not bypass or broaden authorization.
                pass

    def invoke_with_status(self, name: str, argument: str = "", *, idempotency_key: str | None = None) -> tuple[str, str]:
        """Invoke once and preserve whether dispatch completed or failed."""
        if not isinstance(name, str) or not name or len(name) > 128:
            self._record("invalid", "invalid_name")
            return "Invalid tool name.", "invalid"
        if not isinstance(argument, str) or len(argument) > self._max_argument_chars:
            self._record(name, "invalid_argument")
            return "Tool argument is invalid or too long.", "invalid"
        if name not in self._tools:
            self._record(name, "not_found")
            return "Unknown tool.", "not_found"
        try:
            authorized = self._policy.authorize_tool(name)
        except Exception:
            authorized = False
        if not authorized:
            self._record(name, "denied")
            return "Tool blocked by Yuki's local security policy.", "denied"
        handler = self._tools[name]
        idempotent_method = getattr(handler, "invoke_idempotent", None)
        is_idempotent = (getattr(handler, "supports_idempotency", False) is True
                         or callable(idempotent_method))
        if is_idempotent:
            if (not isinstance(idempotency_key, str) or len(idempotency_key) != 64
                    or any(ch not in "0123456789abcdef" for ch in idempotency_key)):
                self._record(name, "idempotency_key_required")
                return "This tool requires a valid idempotency key.", "invalid"
        try:
            if is_idempotent:
                result = str(idempotent_method(argument, idempotency_key=idempotency_key))
            else:
                result = str(handler(argument))
        except Exception:
            self._record(name, "failed")
            return "The tool failed. Check the input and try again.", "failed"
        if len(result) > self._max_result_chars:
            result = result[: self._max_result_chars] + "… [truncated]"
        self._record(name, "completed")
        return result, "completed"

    def invoke(self, name: str, argument: str = "") -> str:
        """Compatibility API returning only the bounded user-facing output."""
        output, _status = self.invoke_with_status(name, argument)
        return output
