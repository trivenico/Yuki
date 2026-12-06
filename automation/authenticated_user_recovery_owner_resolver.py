"""Revalidate authenticated sessions before mapping users to recovery tenants.

This adapter deliberately does not infer tenant ownership from user IDs.
The host application must supply an authoritative user-to-owner mapping.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from core.auth import AuthenticatedUser, BuiltInAuthService


RECOVERY_PERMISSION = "agent:recovery:run"


@dataclass(frozen=True, slots=True)
class AuthenticatedRecoveryPrincipal:
    """Short-lived principal envelope created from a resolved API session."""

    user: AuthenticatedUser
    session_token: str


class AuthenticatedUserRecoveryOwnerResolver:
    """Revalidate a session, require recovery permission, then resolve its owner."""

    def __init__(
        self,
        *,
        auth_service: BuiltInAuthService,
        owner_for_user: Callable[[str], str | None],
        permission: str = RECOVERY_PERMISSION,
    ) -> None:
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not callable(owner_for_user):
            raise TypeError("trusted owner_for_user callback is required")
        if (
            not isinstance(permission, str)
            or not permission
            or permission != permission.strip()
            or len(permission) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in permission)
        ):
            raise ValueError("permission must be canonical bounded text")
        self._auth = auth_service
        self._owner_for_user = owner_for_user
        self._permission = permission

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
            if self._permission not in current_user.permissions:
                return None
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
