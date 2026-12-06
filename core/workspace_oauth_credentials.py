"""Workspace-bound encrypted OAuth credential access.

This service deliberately exposes credentials only to trusted owner/admin
operations. Workspace members may receive safe connection metadata elsewhere,
but membership alone never grants token retrieval or execution authority.
"""
from __future__ import annotations

import re
from typing import Callable, Any

from core.oauth_credential_vault import SQLiteOAuthCredentialVault

_WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")


class WorkspaceOAuthCredentialAccessDenied(PermissionError):
    pass


class WorkspaceOAuthCredentialService:
    """Namespace encrypted credentials by workspace and enforce live policy."""

    def __init__(
        self,
        vault: SQLiteOAuthCredentialVault,
        *,
        authorize: Callable[[Any, str, str], bool],
        consent_check: Callable[[Any, str, str, str, tuple[str, ...]], bool],
    ):
        if not isinstance(vault, SQLiteOAuthCredentialVault):
            raise TypeError("vault must be a SQLiteOAuthCredentialVault")
        if not callable(authorize) or not callable(consent_check):
            raise TypeError("trusted workspace authorization and consent callbacks are required")
        self.vault = vault
        self._authorize = authorize
        self._consent_check = consent_check

    @staticmethod
    def _owner(workspace_id: str) -> str:
        if not isinstance(workspace_id, str) or not _WORKSPACE.fullmatch(workspace_id):
            raise ValueError("invalid_workspace_id")
        # Separate namespace from personal user-owner IDs, even if a user ID
        # happens to have the same textual value as a workspace identifier.
        return "workspace:" + workspace_id

    def _require(self, actor: Any, workspace_id: str) -> str:
        owner = self._owner(workspace_id)
        try:
            allowed = self._authorize(actor, "integrations:manage", workspace_id) is True
        except Exception:
            allowed = False
        if not allowed:
            raise WorkspaceOAuthCredentialAccessDenied("workspace integration access denied")
        return owner

    def _require_consent(self, actor: Any, workspace_id: str, provider_id: str,
                         account_id: str, scopes) -> None:
        try:
            allowed = self._consent_check(
                actor, workspace_id, provider_id, account_id, tuple(scopes),
            ) is True
        except Exception:
            allowed = False
        if not allowed:
            from core.workspace_oauth_registry import WorkspaceOAuthConsentRequired
            raise WorkspaceOAuthConsentRequired("active workspace OAuth consent is required")

    def store(self, *, actor: Any, workspace_id: str, provider_id: str,
              account_id: str, access_token: str, refresh_token: str | None,
              expires_at: int, scopes) -> int:
        owner = self._require(actor, workspace_id)
        self._require_consent(actor, workspace_id, provider_id, account_id, scopes)
        return self.vault.store(
            owner_id=owner, provider_id=provider_id, account_id=account_id,
            access_token=access_token, refresh_token=refresh_token,
            expires_at=expires_at, scopes=scopes,
        )

    def get_for_trusted_execution(self, *, actor: Any, workspace_id: str,
                                  provider_id: str, account_id: str):
        """Return secrets only after the same owner/admin manage authorization."""
        owner = self._require(actor, workspace_id)
        credential = self.vault.get(
            owner_id=owner, provider_id=provider_id, account_id=account_id,
        )
        if credential is not None:
            self._require_consent(actor, workspace_id, provider_id, account_id, credential.scopes)
        return credential

    def rotate(self, *, actor: Any, workspace_id: str, provider_id: str,
               account_id: str, expected_version: int,
               expected_refresh_token: str, access_token: str,
               refresh_token: str | None, expires_at: int, scopes,
               refresh_attempt_id: str | None = None) -> int:
        owner = self._require(actor, workspace_id)
        self._require_consent(actor, workspace_id, provider_id, account_id, scopes)
        return self.vault.rotate(
            owner_id=owner, provider_id=provider_id, account_id=account_id,
            expected_version=expected_version,
            expected_refresh_token=expected_refresh_token,
            access_token=access_token, refresh_token=refresh_token,
            expires_at=expires_at, scopes=scopes,
            refresh_attempt_id=refresh_attempt_id,
        )

    def begin_refresh(self, *, actor: Any, workspace_id: str, provider_id: str,
                      account_id: str, expected_version: int) -> str:
        owner = self._require(actor, workspace_id)
        credential = self.vault.get(owner_id=owner, provider_id=provider_id, account_id=account_id)
        if credential is None:
            raise ValueError("credential_not_found")
        self._require_consent(actor, workspace_id, provider_id, account_id, credential.scopes)
        return self.vault.begin_refresh(
            owner_id=owner, provider_id=provider_id, account_id=account_id,
            expected_version=expected_version,
        )

    def mark_refresh_uncertain(self, *, actor: Any, workspace_id: str, provider_id: str,
                               account_id: str, attempt_id: str) -> bool:
        owner = self._require(actor, workspace_id)
        return self.vault.mark_refresh_uncertain(
            owner_id=owner, provider_id=provider_id, account_id=account_id,
            attempt_id=attempt_id,
        )

    def disconnect(self, *, actor: Any, workspace_id: str, provider_id: str,
                   account_id: str, expected_version: int | None = None) -> bool:
        owner = self._require(actor, workspace_id)
        return self.vault.disconnect(
            owner_id=owner, provider_id=provider_id, account_id=account_id,
            expected_version=expected_version,
        )
