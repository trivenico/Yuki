"""Authenticated, per-invocation approval adapter for sandbox execution.

This adapter does not persist approvals. Its resolver, authorizer, and confirmation
callback must be wired to trusted server-side identity and human-confirmation
infrastructure. It deliberately binds confirmation to the immutable execution
request supplied by the sandbox runner.
"""
from __future__ import annotations

from typing import Any, Callable

from automation.workflow_approval import AuthenticatedPrincipal
from core.coding_task_runner import SandboxExecutionRequest


class AuthenticatedSandboxApproval:
    """Resolve a trusted principal and require authorization plus explicit confirmation."""

    EXECUTE_PERMISSION = "sandbox:execute"

    def __init__(
        self,
        *,
        request_context: Any,
        principal_resolver: Callable[[Any], AuthenticatedPrincipal],
        authorize: Callable[[AuthenticatedPrincipal, SandboxExecutionRequest], bool],
        confirm: Callable[[AuthenticatedPrincipal, SandboxExecutionRequest], bool],
    ) -> None:
        if not callable(principal_resolver) or not callable(authorize) or not callable(confirm):
            raise ValueError("sandbox approval requires trusted resolver, authorizer, and confirmer callbacks")
        self._request_context = request_context
        self._principal_resolver = principal_resolver
        self._authorize = authorize
        self._confirm = confirm

    def __call__(self, request: SandboxExecutionRequest) -> bool:
        if not isinstance(request, SandboxExecutionRequest):
            raise PermissionError("sandbox approval request is invalid")
        try:
            principal = self._principal_resolver(self._request_context)
            if not isinstance(principal, AuthenticatedPrincipal):
                raise PermissionError("no trusted sandbox principal was resolved")
            if (
                type(principal.actor_id) is not str or not principal.actor_id.strip()
                or len(principal.actor_id) > 200 or chr(0) in principal.actor_id
                or type(principal.session_id) is not str or not principal.session_id.strip()
                or len(principal.session_id) > 512 or chr(0) in principal.session_id
                or type(principal.permissions) is not frozenset
                or any(type(permission) is not str for permission in principal.permissions)
            ):
                raise PermissionError("authenticated sandbox principal is incomplete")
            if self.EXECUTE_PERMISSION not in principal.permissions:
                raise PermissionError("missing sandbox execution permission")
            if self._authorize(principal, request) is not True:
                raise PermissionError("principal is not authorized for this sandbox request")
            if self._confirm(principal, request) is not True:
                raise PermissionError("sandbox operation was not explicitly confirmed")
            return True
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError("sandbox approval failed closed") from exc
