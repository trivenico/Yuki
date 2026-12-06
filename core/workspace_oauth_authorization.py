"""Workspace-bound adapter for the existing validated OAuth authorization service."""
from __future__ import annotations

import re
from typing import Any

from core.oauth_authorization_service import OAuthAuthorizationService


class WorkspaceOAuthVaultAdapter:
    """Adapt workspace credential policy to OAuthAuthorizationService's vault protocol."""

    def __init__(self, credentials, *, actor: Any, workspace_id: str,
                 provider_id: str, account_id: str):
        from core.workspace_oauth_credentials import WorkspaceOAuthCredentialService
        if not isinstance(credentials, WorkspaceOAuthCredentialService):
            raise TypeError("workspace credential service is required")
        if not re.fullmatch(r"ws-[A-Za-z0-9_-]{20,80}", workspace_id or ""):
            raise ValueError("invalid_workspace_id")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}", provider_id or ""):
            raise ValueError("invalid_provider_id")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}", account_id or ""):
            raise ValueError("invalid_account_id")
        self.credentials, self.actor = credentials, actor
        self.workspace_id, self.provider_id, self.account_id = workspace_id, provider_id, account_id
        self.owner_id = "workspace:" + workspace_id

    def _check(self, owner_id, provider_id, account_id):
        if (owner_id != self.owner_id or provider_id != self.provider_id
                or account_id != self.account_id):
            raise PermissionError("workspace OAuth credential binding mismatch")

    def store(self, *, owner_id, provider_id, account_id, access_token,
              refresh_token, expires_at, scopes):
        self._check(owner_id, provider_id, account_id)
        return self.credentials.store(
            actor=self.actor, workspace_id=self.workspace_id,
            provider_id=provider_id, account_id=account_id,
            access_token=access_token, refresh_token=refresh_token,
            expires_at=expires_at, scopes=scopes,
        )

    def disconnect(self, *, owner_id, provider_id, account_id, expected_version=None):
        self._check(owner_id, provider_id, account_id)
        return self.credentials.disconnect(
            actor=self.actor, workspace_id=self.workspace_id,
            provider_id=provider_id, account_id=account_id,
            expected_version=expected_version,
        )


class WorkspaceOAuthAuthorizationService:
    """Bind the existing PKCE/token-validation engine to one workspace principal."""

    def __init__(self, service: OAuthAuthorizationService, vault_adapter: WorkspaceOAuthVaultAdapter):
        if not isinstance(service, OAuthAuthorizationService):
            raise TypeError("validated OAuthAuthorizationService is required")
        if not isinstance(vault_adapter, WorkspaceOAuthVaultAdapter):
            raise TypeError("workspace vault adapter is required")
        if service._vault is not vault_adapter:
            raise ValueError("OAuth service must persist through the bound workspace vault adapter")
        if service._provider_id != vault_adapter.provider_id or service._account_id != vault_adapter.account_id:
            raise ValueError("OAuth service provider/account binding mismatch")
        self.service, self.vault = service, vault_adapter

    @property
    def provider_id(self):
        return self.vault.provider_id

    @property
    def account_id(self):
        return self.vault.account_id

    @property
    def scopes(self):
        return tuple(self.service._authorization_scopes)

    def begin(self, *, session_id: str):
        return self.service.begin(owner_id=self.vault.owner_id, session_id=session_id)

    def complete(self, *, session_id: str, callback_url: str):
        return self.service.complete(
            owner_id=self.vault.owner_id, session_id=session_id, callback_url=callback_url,
        )

    def discard_unregistered_grant(self, *, account_id: str, credential_version: int):
        return self.service.discard_unregistered_grant(
            owner_id=self.vault.owner_id, account_id=account_id,
            credential_version=credential_version,
        )
