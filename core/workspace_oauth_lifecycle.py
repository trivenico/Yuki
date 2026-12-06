"""Coordinate workspace OAuth credential deletion and consent revocation.

Provider-side revocation is best-effort; local credential deletion is the
security boundary. This is an idempotent saga, not a cross-database transaction.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from core.workspace_oauth_credentials import WorkspaceOAuthCredentialService
from core.workspace_oauth_registry import (
    SQLiteWorkspaceOAuthRegistry, WorkspaceOAuthConsentRequired,
)


@dataclass(frozen=True)
class WorkspaceOAuthDisconnectResult:
    credential_deleted: bool
    consent_revoked: bool
    provider_revocation_attempted: bool
    provider_revoked: bool


class WorkspaceOAuthLifecycleService:
    def __init__(
        self,
        credentials: WorkspaceOAuthCredentialService,
        registry: SQLiteWorkspaceOAuthRegistry,
        *,
        provider_revoker: Callable[[str, str, Any], bool] | None = None,
    ):
        if not isinstance(credentials, WorkspaceOAuthCredentialService):
            raise TypeError("workspace credential service is required")
        if not isinstance(registry, SQLiteWorkspaceOAuthRegistry):
            raise TypeError("workspace OAuth registry is required")
        if provider_revoker is not None and not callable(provider_revoker):
            raise TypeError("provider revoker must be callable")
        self.credentials = credentials
        self.registry = registry
        self._provider_revoker = provider_revoker

    def disconnect(
        self, *, actor: Any, actor_id: str, workspace_id: str,
        provider_id: str, account_id: str,
    ) -> WorkspaceOAuthDisconnectResult:
        # Read only inside the trusted service boundary; never return token data.
        try:
            credential = self.credentials.get_for_trusted_execution(
                actor=actor, workspace_id=workspace_id,
                provider_id=provider_id, account_id=account_id,
            )
        except WorkspaceOAuthConsentRequired:
            # Consent may already have been revoked during a prior partial saga.
            credential = None
        attempted = credential is not None and self._provider_revoker is not None
        remote_revoked = False
        if attempted:
            try:
                remote_revoked = self._provider_revoker(
                    provider_id, account_id, credential,
                ) is True
            except Exception:
                # Remote failure must not preserve local bearer credentials.
                remote_revoked = False

        # Delete local secret material before changing safe metadata/consent.
        deleted = self.credentials.disconnect(
            actor=actor, workspace_id=workspace_id,
            provider_id=provider_id, account_id=account_id,
        )
        revoked = self.registry.revoke_consent(
            actor=actor, actor_id=actor_id, workspace_id=workspace_id,
            provider_id=provider_id, account_id=account_id,
        )
        return WorkspaceOAuthDisconnectResult(
            credential_deleted=deleted,
            consent_revoked=revoked,
            provider_revocation_attempted=attempted,
            provider_revoked=remote_revoked,
        )
