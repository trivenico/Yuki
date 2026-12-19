"""Fresh-session, workspace-scoped authorization for Knowledge Core.

The transport layer must supply the bearer token; callers must invoke
authorize() again at each protected boundary (read, activation, retrieval).
This adapter never treats cached actor permissions as proof of a live session.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Callable, Any


class WorkspaceAuthorizationError(PermissionError):
    """A live session or current workspace grant could not be established."""


@dataclass(frozen=True)
class WorkspaceAuthorization:
    actor_id: str
    session_fingerprint: str
    workspace_id: str
    resource_id: str
    action: str
    policy_revision: str
    task_id: str | None = None
    delegation_id: str | None = None


class FreshWorkspaceAuthorizer:
    """Re-resolve authentication and workspace grants for every operation.

    resolve_session(token) must consult the authoritative live session store.
    membership_check(user_id, workspace_id, resource_id, action, policy_revision)
    must consult current workspace membership and resource-specific policy.
    audit(event) must durably record the decision or raise.
    """

    def __init__(
        self,
        *,
        resolve_session: Callable[[str], Any],
        membership_check: Callable[[str, str, str, str, str], bool],
        audit: Callable[[dict[str, Any]], None],
    ) -> None:
        if not callable(resolve_session) or not callable(membership_check) or not callable(audit):
            raise TypeError("session, membership, and audit callbacks are required")
        self._resolve_session = resolve_session
        self._membership_check = membership_check
        self._audit = audit

    @staticmethod
    def _required(value: str, name: str, maximum: int = 256) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
            raise ValueError(f"{name} must be bounded non-empty text")
        return value

    def authorize(
        self,
        *,
        session_token: str,
        workspace_id: str,
        resource_id: str,
        action: str,
        policy_revision: str,
        task_id: str | None = None,
        delegation_id: str | None = None,
    ) -> WorkspaceAuthorization:
        """Return a short-lived authorization context, or fail closed.

        The context is evidence for this single operation, not a bearer
        capability. Re-call authorize() at the next security boundary.
        """
        token = self._required(session_token, "session_token", 512)
        workspace = self._required(workspace_id, "workspace_id")
        resource = self._required(resource_id, "resource_id")
        operation = self._required(action, "action", 128)
        revision = self._required(policy_revision, "policy_revision", 128)
        if task_id is not None:
            task_id = self._required(task_id, "task_id")
        if delegation_id is not None:
            delegation_id = self._required(delegation_id, "delegation_id")

        fingerprint = hashlib.sha256(token.encode("utf-8")).hexdigest()
        actor_id = "unknown"
        try:
            user = self._resolve_session(token)
            if user is None:
                raise WorkspaceAuthorizationError("live authentication session required")
            actor_id = self._required(getattr(user, "user_id", None), "authenticated user id")
            allowed = self._membership_check(
                actor_id, workspace, resource, operation, revision
            )
            if allowed is not True:
                raise WorkspaceAuthorizationError("workspace or resource authorization denied")
            context = WorkspaceAuthorization(
                actor_id=actor_id,
                session_fingerprint=fingerprint,
                workspace_id=workspace,
                resource_id=resource,
                action=operation,
                policy_revision=revision,
                task_id=task_id,
                delegation_id=delegation_id,
            )
            self._audit({
                "actor_id": actor_id,
                "session_fingerprint": fingerprint,
                "workspace_id": workspace,
                "resource_id": resource,
                "action": operation,
                "policy_revision": revision,
                "task_id": task_id,
                "delegation_id": delegation_id,
                "outcome": "allowed",
            })
            return context
        except WorkspaceAuthorizationError as exc:
            try:
                self._audit({
                    "actor_id": actor_id,
                    "session_fingerprint": fingerprint,
                    "workspace_id": workspace,
                    "resource_id": resource,
                    "action": operation,
                    "policy_revision": revision,
                    "task_id": task_id,
                    "delegation_id": delegation_id,
                    "outcome": "denied",
                    "reason": type(exc).__name__,
                })
            except Exception:
                # A denial must not be replaced by an audit backend exception:
                # keep the boundary fail-closed and expose only a generic error.
                raise WorkspaceAuthorizationError(
                    "workspace authorization unavailable"
                ) from None
            raise
        except Exception as exc:
            # Audit failures also deny: do not return an authorization context.
            try:
                self._audit({
                    "actor_id": actor_id,
                    "session_fingerprint": fingerprint,
                    "workspace_id": workspace,
                    "resource_id": resource,
                    "action": operation,
                    "policy_revision": revision,
                    "task_id": task_id,
                    "delegation_id": delegation_id,
                    "outcome": "denied",
                    "reason": "authorization_unavailable",
                })
            except Exception:
                pass
            raise WorkspaceAuthorizationError("workspace authorization unavailable") from exc
