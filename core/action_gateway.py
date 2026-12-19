"""Authenticated, request-scoped gateway for every protected tool action.

The gateway is a GuardedToolRuntime subtype so existing StructuredToolProtocol
callers can adopt it without a second dispatch path. Every registered handler
must accept trusted request context; authorization and a durable pre-execution
audit record are mandatory and fail closed.
"""
from __future__ import annotations

from typing import Any, Callable

from core.guarded_tool_runtime import GuardedToolRuntime
from core.tool_execution_context import ToolExecutionContext


class _AllowAfterGatewayAuthorization:
    """The gateway performs identity/permission checks before base dispatch."""

    @staticmethod
    def authorize_tool(_name: str) -> bool:
        return True


class AuthenticatedActionGateway(GuardedToolRuntime):
    """Guarded dispatch requiring actor authorization and durable audit."""

    def __init__(
        self,
        tools: dict[str, Any],
        *,
        authorize: Callable[[ToolExecutionContext, str], bool],
        audit: Callable[[dict[str, str]], None],
        max_argument_chars: int = 20_000,
        max_result_chars: int = 4_000,
    ) -> None:
        if not callable(authorize):
            raise TypeError("authorize_callback_required")
        if not callable(audit):
            raise TypeError("durable_audit_callback_required")
        if not isinstance(tools, dict) or not tools:
            raise ValueError("protected_action_handlers_required")
        for name, handler in tools.items():
            if not callable(getattr(handler, "invoke_with_context", None)):
                raise TypeError("every_protected_handler_must_accept_context")
        self._authorize_actor_action = authorize
        self._durable_audit = audit
        super().__init__(
            tools,
            _AllowAfterGatewayAuthorization(),
            max_argument_chars=max_argument_chars,
            max_result_chars=max_result_chars,
            context_required_tools=set(tools),
            legacy_tools=set(),
        )

    @staticmethod
    def _event(context: ToolExecutionContext, name: str, phase: str, outcome: str) -> dict[str, str]:
        return {
            "actor_id": context.actor_id,
            "request_id": context.request_id,
            "tool_name": name,
            "phase": phase,
            "outcome": outcome,
        }

    def invoke(self, name: str, argument: str = "", *, execution_context: Any = None) -> str:
        if not isinstance(execution_context, ToolExecutionContext):
            self._record(name if isinstance(name, str) else "invalid", "missing_or_invalid_context")
            return "A trusted authenticated execution context is required."
        if not isinstance(name, str) or name not in self.registered_tool_names:
            self._record("invalid", "not_found")
            return "Unknown protected action."
        try:
            authorized = self._authorize_actor_action(execution_context, name) is True
        except Exception:
            authorized = False
        if not authorized:
            self._record(name, "actor_denied")
            return "Protected action denied by actor policy."
        try:
            # Persist before the side effect. If this fails, no handler is called.
            self._durable_audit(self._event(execution_context, name, "before", "authorized"))
        except Exception:
            self._record(name, "audit_unavailable")
            return "Protected action denied because durable audit is unavailable."
        result = super().invoke(name, argument, execution_context=execution_context)
        try:
            self._durable_audit(self._event(
                execution_context, name, "after",
                "returned" if result else "empty_result",
            ))
        except Exception:
            # The pre-execution record remains durable and marks the action as
            # requiring reconciliation; never pretend the side effect was rolled back.
            self._record(name, "audit_finalization_failed")
            return "Action returned, but audit finalization failed; operator review is required."
        return result

def build_authenticated_action_protocol(
    tools: dict[str, Any],
    *,
    authorize: Callable[[ToolExecutionContext, str], bool],
    audit: Callable[[dict[str, str]], None],
):
    """Build the protocol object accepted by Yuki's request-scoped API binding."""
    from core.structured_tool_protocol import StructuredToolProtocol

    return StructuredToolProtocol(AuthenticatedActionGateway(
        tools, authorize=authorize, audit=audit,
    ))
