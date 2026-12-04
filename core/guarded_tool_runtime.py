"""Guarded dispatch for explicitly registered CLI tools."""
from __future__ import annotations

import json
from typing import Any, Callable

from core.tool_execution_context import ToolExecutionContext


_IDENTITY_ARGUMENT_KEYS = frozenset({
    "actor_id", "user_id", "principal_id", "session_token", "access_token",
    "bearer_token", "token", "workspace_id", "workspace", "source_id",
    "source_ids", "scope_id", "tenant_id", "request_id", "delegation_id",
})


def _contains_identity_override(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            (isinstance(key, str) and key.lower() in _IDENTITY_ARGUMENT_KEYS)
            or _contains_identity_override(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_identity_override(item) for item in value)
    return False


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
        legacy_tools: set[str] | frozenset[str] = frozenset(),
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
        if not isinstance(legacy_tools, (set, frozenset)):
            raise TypeError("legacy_tools must be a set or frozenset")
        if any(not isinstance(name, str) for name in legacy_tools):
            raise TypeError("legacy tool names must be strings")
        if not legacy_tools.issubset(tools):
            raise ValueError("legacy_tools must name registered tools")
        if context_required_tools is None:
            context_required_tools = set(tools) - set(legacy_tools)
        elif not isinstance(context_required_tools, (set, frozenset)):
            raise TypeError("context_required_tools must be a set or frozenset")
        if any(not isinstance(name, str) for name in context_required_tools):
            raise TypeError("context-required tool names must be strings")
        if not context_required_tools.issubset(tools):
            raise ValueError("context_required_tools must name registered tools")
        if set(context_required_tools) & set(legacy_tools):
            raise ValueError("a tool cannot be both context-required and legacy")
        if set(context_required_tools) | set(legacy_tools) != set(tools):
            raise ValueError("every registered tool must be classified as context-required or explicitly legacy")
        for name in context_required_tools:
            if not callable(getattr(tools[name], "invoke_with_context", None)):
                raise TypeError("context-required tools must implement invoke_with_context")
        self._tools = dict(tools)
        self._context_required_tools = frozenset(context_required_tools)
        self._legacy_tools = frozenset(legacy_tools)
        self._policy = policy
        self._audit = audit
        self._max_argument_chars = max_argument_chars
        self._max_result_chars = max_result_chars

    def _record(self, name: str, outcome: str) -> None:
        if self._audit is not None:
            try:
                self._audit("tool:" + name[:128], outcome)
            except Exception:
                # Telemetry failure must not bypass or broaden authorization.
                pass

    def invoke(
        self, name: str, argument: str = "",
        *, execution_context: ToolExecutionContext | None = None,
    ) -> str:
        if execution_context is not None and not isinstance(execution_context, ToolExecutionContext):
            self._record("invalid", "invalid_execution_context")
            return "Tool execution context is invalid."
        if not isinstance(name, str) or not name or len(name) > 128:
            self._record("invalid", "invalid_name")
            return "Invalid tool name."
        if not isinstance(argument, str) or len(argument) > self._max_argument_chars:
            self._record(name, "invalid_argument")
            return "Tool argument is invalid or too long."
        if name not in self._tools:
            self._record(name, "not_found")
            return "Unknown tool."
        if name in self._context_required_tools:
            if execution_context is None:
                self._record(name, "context_required")
                return "Tool blocked because authenticated execution context is required."
            try:
                parsed_argument = json.loads(argument)
            except (TypeError, ValueError):
                self._record(name, "invalid_context_tool_arguments")
                return "Protected tool arguments must be a JSON object."
            if not isinstance(parsed_argument, dict) or _contains_identity_override(parsed_argument):
                self._record(name, "untrusted_identity_argument")
                return "Protected tool arguments cannot select identity or workspace scope."
        try:
            authorized = self._policy.authorize_tool(name)
        except Exception:
            authorized = False
        if not authorized:
            self._record(name, "denied")
            return "Tool blocked by Yuki's local security policy."
        try:
            handler = self._tools[name]
            if name in self._context_required_tools:
                result = str(handler.invoke_with_context(argument, execution_context))
            else:
                result = str(handler(argument))
        except Exception:
            self._record(name, "failed")
            return "The tool failed. Check the input and try again."
        if len(result) > self._max_result_chars:
            result = result[: self._max_result_chars] + "… [truncated]"
        self._record(name, "completed")
        return result


class SessionBoundToolHandler:
    """Wrap a protected reader with live-session and actor binding checks.

    The wrapped reader must still enforce resource/workspace authorization.
    Session identity and the monotonic authorization version are checked before
    the read and again before returning content. Security-relevant account
    changes during a read therefore cannot release protected output, even if
    the account is changed back before the read completes.
    """

    def __init__(self, auth_service: Any, reader: Callable[[str, Any], Any]):
        if not callable(getattr(auth_service, "resolve_session", None)):
            raise TypeError("auth_service must provide resolve_session(token)")
        if not callable(reader):
            raise TypeError("reader must be callable")
        self._auth = auth_service
        self._reader = reader

    def __call__(self, argument: str) -> str:
        raise PermissionError("protected tool requires authenticated execution context")

    def invoke_with_context(self, argument: str, context: ToolExecutionContext) -> str:
        if not isinstance(context, ToolExecutionContext):
            return "Protected data access denied."
        principal = self._auth.resolve_session(context.session_token)
        if principal is None or principal.user_id != context.actor_id:
            return "Protected data access denied."
        authorization_version = getattr(principal, "authorization_version", None)
        if type(authorization_version) is not int or authorization_version < 1:
            return "Protected data access denied."
        result = self._reader(argument, principal)
        # Materialize lazy/custom reader output before the post-read authorization
        # check so no protected conversion or deferred work occurs after it.
        try:
            result_text = str(result)
        except Exception:
            return "Protected data access denied."
        current = self._auth.resolve_session(context.session_token)
        if (
            current is None
            or current.user_id != context.actor_id
            or type(getattr(current, "authorization_version", None)) is not int
            or getattr(current, "authorization_version", None) < 1
            or getattr(current, "authorization_version", None) != authorization_version
        ):
            return "Protected data access denied."
        return result_text
