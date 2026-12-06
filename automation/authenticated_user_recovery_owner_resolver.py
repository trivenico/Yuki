"""Revalidate authenticated sessions before mapping users to recovery tenants.

This adapter deliberately does not infer tenant ownership from user IDs.
The host application must supply an authoritative user-to-owner mapping.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

from core.auth import AuthenticatedUser, BuiltInAuthService




@dataclass(frozen=True, slots=True)
class AuthenticatedRecoveryPrincipal:
    """Short-lived principal envelope created from a resolved API session."""

    user: AuthenticatedUser
    session_token: str
    workspace_id: str | None = None


class AuthenticatedUserRecoveryOwnerResolver:
    """Revalidate a session, enforce an allowed role, then resolve its owner."""

    def __init__(
        self,
        *,
        auth_service: BuiltInAuthService,
        owner_for_user: Callable[[str], str | None],
        allowed_roles: frozenset[str] = frozenset({"admin", "operator"}),
        workspace_for_user: Callable[[str, str], str | None] | None = None,
    ) -> None:
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not callable(owner_for_user):
            raise TypeError("trusted owner_for_user callback is required")
        if (
            not isinstance(allowed_roles, (set, frozenset))
            or not allowed_roles
            or not allowed_roles.issubset({"admin", "operator", "user"})
        ):
            raise ValueError("allowed_roles must be a non-empty set of known roles")
        if workspace_for_user is not None and not callable(workspace_for_user):
            raise TypeError("workspace_for_user must be callable")
        self._auth = auth_service
        self._owner_for_user = owner_for_user
        self._workspace_for_user = workspace_for_user
        self._allowed_roles = frozenset(allowed_roles)

    def __call__(self, principal: AuthenticatedRecoveryPrincipal) -> str | None:
        if not isinstance(principal, AuthenticatedRecoveryPrincipal):
            return None
        if not isinstance(principal.user, AuthenticatedUser):
            return None
        token = principal.session_token
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return None
        try:
            current_user = self._auth.resolve_session(token)
            if current_user is None or current_user.user_id != principal.user.user_id:
                return None
            if current_user.role not in self._allowed_roles:
                return None
            selected_workspace = principal.workspace_id
            if selected_workspace is not None:
                if (not isinstance(selected_workspace, str)
                    or not re.fullmatch(r"ws-[A-Za-z0-9_-]{20,80}", selected_workspace)
                    or self._workspace_for_user is None):
                    return None
                owner_id = self._workspace_for_user(current_user.user_id, selected_workspace)
                if owner_id != selected_workspace:
                    return None
            else:
                owner_id = self._owner_for_user(current_user.user_id)
        except Exception:
            # Authentication and tenant mapping failures are deliberately
            # indistinguishable to the caller.
            return None
        if (
            not isinstance(owner_id, str)
            or not owner_id
            or owner_id != owner_id.strip()
            or len(owner_id) > 200
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            return None
        return owner_id
