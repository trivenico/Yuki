"""Guarded dispatch for explicitly registered CLI tools."""
from __future__ import annotations

import json
from typing import Any, Callable

from core.tool_execution_context import ToolExecutionContext
from core.authorization import AuthorizationRequest, AuthorizationPolicy, Principal, evaluate_authorization
from core.authorization_gateway import AuthorizationGateway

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
        legacy_tools: set[str] | frozenset[str] | None = None,
        principal: Principal | None = None,
        policy_revision: str | None = None,
        task_id: str | None = None,
        delegation_id: str | None = None,
        approval_id: str | None = None,
        risk: str = "medium",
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
        self._authorization_gateway = isinstance(policy, AuthorizationGateway)
        self._typed_policy = self._authorization_gateway or callable(getattr(policy, "authorize", None))
        if self._typed_policy:
            if self._authorization_gateway:
                if not isinstance(principal, Principal):
                    raise TypeError("central authorization requires a trusted Principal")
            elif not isinstance(policy, AuthorizationPolicy) or not isinstance(principal, Principal):
                raise TypeError("typed authorization requires AuthorizationPolicy and Principal")
            AuthorizationRequest(
                principal=principal, action="tool:invoke", resource="tool:configuration",
                risk=risk, task_id=task_id, delegation_id=delegation_id,
                approval_id=approval_id, expected_policy_revision=policy_revision,
            )
        elif not callable(getattr(policy, "authorize_tool", None)):
            raise TypeError("policy must provide authorize_tool(name) or authorize(request)")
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
        for name in protected:
            if not callable(getattr(tools[name], "invoke_with_context", None)):
                raise TypeError("context-required tools must implement invoke_with_context")
        self._tools = dict(tools)
        self._context_required_tools = frozenset(protected)
        self._legacy_tools = frozenset(legacy)
        self._policy = policy
        self._principal = principal
        self._policy_revision = policy_revision
        self._task_id = task_id
        self._delegation_id = delegation_id
        self._approval_id = approval_id
        self._risk = risk
        self._audit = audit
        self._max_argument_chars = max_argument_chars
        self._max_result_chars = max_result_chars

    @property
    def tool_names(self) -> frozenset[str]:
        """Expose registered names for trusted composition checks, never handlers."""
        return frozenset(self._tools)

    @property
    def context_required_tool_names(self) -> frozenset[str]:
        """Expose which registered tools require trusted request context."""
        return self._context_required_tools

    @property
    def authorization_gateway(self):
        """Return the central audited gateway when configured."""
        return self._policy if self._authorization_gateway else None

    @property
    def policy_revision(self) -> str | None:
        """Expose the expected policy revision for strict host composition checks."""
        return self._policy_revision

    @property
    def principal(self) -> Principal | None:
        """Return the host-resolved principal bound to typed tool authorization."""
        return self._principal

    def _authorized(self, name: str) -> bool:
        try:
            if self._typed_policy:
                request = AuthorizationRequest(
                    principal=self._principal,
                    action="tool:invoke",
                    resource="tool:" + name,
                    risk=self._risk,
                    task_id=self._task_id,
                    delegation_id=self._delegation_id,
                    approval_id=self._approval_id,
                    expected_policy_revision=self._policy_revision,
                )
                if self._authorization_gateway:
                    return self._policy.authorize(request).allowed is True
                return evaluate_authorization(self._policy, request).allowed is True
            return self._policy.authorize_tool(name) is True
        except Exception:
            return False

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
        if name in self._context_required_tools:
            try:
                parsed_argument = json.loads(argument)
            except (TypeError, ValueError):
                self._record(name, "invalid_context_tool_arguments")
                return "Protected tool arguments must be a JSON object."
            if not isinstance(parsed_argument, dict) or _contains_identity_override(parsed_argument):
                self._record(name, "untrusted_identity_argument")
                return "Protected tool arguments cannot select identity or workspace scope."
        if not self._authorized(name):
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



class SessionBoundToolHandler:
    """Revalidate the live session and authorization version around protected reads.

    The wrapped reader must still enforce workspace/resource permissions. The
    pre/post checks prevent output from being released when role or account
    status changes while a read is in flight.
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
        version = getattr(principal, "authorization_version", None)
        if type(version) is not int or version < 1:
            return "Protected data access denied."
        try:
            result_text = str(self._reader(argument, principal))
        except Exception:
            return "Protected data access denied."
        current = self._auth.resolve_session(context.session_token)
        if (
            current is None or current.user_id != context.actor_id
            or type(getattr(current, "authorization_version", None)) is not int
            or current.authorization_version != version
        ):
            return "Protected data access denied."
        return result_text
