"""Consent-bound, fenced workspace OAuth refresh orchestration."""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Callable, Mapping

from core.oauth_credential_vault import OAuthCredentialError
from core.workspace_oauth_credentials import WorkspaceOAuthCredentialService


class WorkspaceOAuthRefreshError(RuntimeError):
    """Stable refresh failure; never contains provider payloads or credentials."""


@dataclass(frozen=True)
class WorkspaceOAuthRefreshResult:
    status: str
    credential_version: int
    expires_at: int


class WorkspaceOAuthRefreshService:
    """Perform at-most-one provider refresh attempt per credential generation."""

    def __init__(
        self,
        credentials: WorkspaceOAuthCredentialService,
        *,
        exchange: Callable[[Any], Mapping[str, Any]],
        verify_identity: Callable[[str], bool],
        clock: Callable[[], float] = time.time,
        refresh_leeway_seconds: int = 300,
    ):
        if not isinstance(credentials, WorkspaceOAuthCredentialService):
            raise TypeError("workspace credential service is required")
        if not callable(exchange) or not callable(verify_identity) or not callable(clock):
            raise TypeError("trusted exchange, identity verifier, and clock are required")
        if type(refresh_leeway_seconds) is not int or not 0 <= refresh_leeway_seconds <= 86400:
            raise ValueError("invalid_refresh_leeway")
        self.credentials = credentials
        self._exchange = exchange
        self._verify_identity = verify_identity
        self._clock = clock
        self._leeway = refresh_leeway_seconds

    def refresh(self, *, actor: Any, workspace_id: str,
                provider_id: str, account_id: str) -> WorkspaceOAuthRefreshResult:
        credential = self.credentials.get_for_trusted_execution(
            actor=actor, workspace_id=workspace_id,
            provider_id=provider_id, account_id=account_id,
        )
        if credential is None:
            raise WorkspaceOAuthRefreshError("credential_not_found")
        if credential.refresh_token is None:
            raise WorkspaceOAuthRefreshError("reauthorization_required")
        if credential.expires_at > int(self._clock()) + self._leeway:
            return WorkspaceOAuthRefreshResult(
                "not_due", credential.version, credential.expires_at,
            )

        try:
            attempt_id = self.credentials.begin_refresh(
                actor=actor, workspace_id=workspace_id,
                provider_id=provider_id, account_id=account_id,
                expected_version=credential.version,
            )
        except OAuthCredentialError as exc:
            if str(exc) == "refresh_outcome_uncertain":
                raise WorkspaceOAuthRefreshError("reauthorization_required") from None
            raise WorkspaceOAuthRefreshError("refresh_not_started") from None
        except Exception:
            raise WorkspaceOAuthRefreshError("refresh_not_started") from None

        try:
            # The callback is host-owned: it must use fixed provider endpoints,
            # pinned transport, client authentication and bounded timeouts.
            response = self._exchange(credential)
            if not isinstance(response, Mapping):
                raise ValueError("invalid_refresh_response")
            allowed = {"access_token", "refresh_token", "expires_at", "scopes"}
            if set(response) - allowed or not {"access_token", "expires_at"}.issubset(response):
                raise ValueError("invalid_refresh_response")
            access_token = response["access_token"]
            refresh_token = response.get("refresh_token")
            expires_at = response["expires_at"]
            scopes = response.get("scopes", credential.scopes)
            if (not isinstance(access_token, str) or not access_token
                    or (refresh_token is not None and not isinstance(refresh_token, str))
                    or type(expires_at) is not int
                    or not isinstance(scopes, (tuple, list))
                    or not set(scopes).issubset(set(credential.scopes))):
                raise ValueError("invalid_refresh_response")
            if self._verify_identity(access_token) is not True:
                raise ValueError("refreshed_identity_mismatch")
            version = self.credentials.rotate(
                actor=actor, workspace_id=workspace_id,
                provider_id=provider_id, account_id=account_id,
                expected_version=credential.version,
                expected_refresh_token=credential.refresh_token,
                access_token=access_token, refresh_token=refresh_token,
                expires_at=expires_at, scopes=tuple(scopes),
                refresh_attempt_id=attempt_id,
            )
            return WorkspaceOAuthRefreshResult("refreshed", version, expires_at)
        except Exception:
            # A network timeout, invalid response, verifier failure or failed
            # local CAS may all occur after the provider consumed the old token.
            # Never automatically replay this refresh generation.
            try:
                self.credentials.mark_refresh_uncertain(
                    actor=actor, workspace_id=workspace_id,
                    provider_id=provider_id, account_id=account_id,
                    attempt_id=attempt_id,
                )
            except Exception:
                pass
            raise WorkspaceOAuthRefreshError("refresh_outcome_uncertain_reauthorization_required") from None
