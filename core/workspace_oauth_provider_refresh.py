"""Provider-bound adapter for validated OAuth refresh exchanges."""
from __future__ import annotations

from typing import Any

from core.oauth_authorization_service import OAuthAuthorizationService
from core.workspace_oauth_refresh import WorkspaceOAuthRefreshService
from core.workspace_oauth_credentials import WorkspaceOAuthCredentialService


class WorkspaceOAuthProviderRefreshAdapter:
    """Bind one trusted OAuth provider configuration to one workspace account."""

    def __init__(
        self,
        authorization: OAuthAuthorizationService,
        credentials: WorkspaceOAuthCredentialService,
    ):
        if not isinstance(authorization, OAuthAuthorizationService):
            raise TypeError("trusted OAuth authorization service is required")
        if not isinstance(credentials, WorkspaceOAuthCredentialService):
            raise TypeError("workspace OAuth credential service is required")
        self.authorization = authorization
        self.credentials = credentials
        self.provider_id = authorization.provider_id
        self.account_id = authorization.account_id

    def build_service(
        self, *, verify_identity=None, clock=None, refresh_leeway_seconds: int = 300,
    ) -> WorkspaceOAuthRefreshService:
        """Build a refresh service whose network exchange is fixed to this provider."""
        if verify_identity is not None:
            raise ValueError("identity verification is owned by the OAuth provider configuration")
        kwargs: dict[str, Any] = {
            "exchange": lambda credential: self.authorization.exchange_refresh_token(
                refresh_token=credential.refresh_token,
                requested_scopes=credential.scopes,
            ),
            "verify_identity": lambda _token: True,
            "refresh_leeway_seconds": refresh_leeway_seconds,
        }
        if clock is not None:
            kwargs["clock"] = clock
        return WorkspaceOAuthRefreshService(self.credentials, **kwargs)

    def refresh(self, *, actor: Any, workspace_id: str,
                provider_id: str, account_id: str, clock=None):
        if provider_id != self.provider_id or account_id != self.account_id:
            raise ValueError("provider_account_binding_mismatch")
        service = self.build_service(clock=clock)
        return service.refresh(
            actor=actor, workspace_id=workspace_id,
            provider_id=self.provider_id, account_id=self.account_id,
        )
