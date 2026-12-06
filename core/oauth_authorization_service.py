"""Trusted OAuth authorization-code exchange coordinator.

This service composes existing PKCE, durable transaction, pinned transport,
strict token-response validation, and encrypted credential-vault primitives.
It is a host-side building block; it does not expose an HTTP callback route.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit
import secrets

from core.oauth2_pkce import (
    OAuthAuthorizationError,
    create_pkce_authorization_request,
    validate_oauth_authorization_callback,
)
from core.oauth_token_response import validate_oauth_token_response


class OAuthAuthorizationServiceError(RuntimeError):
    """Stable, non-sensitive authorization orchestration failure."""


class OAuthAuthorizationService:
    """Run a single provider authorization flow under a trusted host identity."""

    def __init__(
        self, *, transaction_store, credential_vault, transport,
        provider_id: str, account_id: str, client_id: str,
        authorization_endpoint: str, token_endpoint: str,
        allowed_authorization_hosts, redirect_uri: str,
        issuer: str, resource: str, scopes, identity_verifier,
        authorization_response_iss_parameter_supported: bool = False,
        oidc_verifier=None,
    ):
        required = {
            "provider_id": provider_id, "account_id": account_id,
            "client_id": client_id, "authorization_endpoint": authorization_endpoint,
            "token_endpoint": token_endpoint, "redirect_uri": redirect_uri,
            "issuer": issuer, "resource": resource,
        }
        if any(not isinstance(value, str) or not value.strip() for value in required.values()):
            raise ValueError("trusted OAuth provider configuration is incomplete")
        if not callable(getattr(transaction_store, "create", None)) or not callable(
            getattr(transaction_store, "consume", None)
        ):
            raise TypeError("a durable OAuth transaction store is required")
        if not callable(getattr(credential_vault, "store", None)):
            raise TypeError("an encrypted OAuth credential vault is required")
        if not callable(getattr(transport, "request_form", None)):
            raise TypeError("a pinned OAuth form transport is required")
        if not callable(getattr(identity_verifier, "verify", None)):
            raise TypeError("a trusted provider identity verifier is required")
        if not isinstance(scopes, (list, tuple)) or not scopes:
            raise ValueError("at least one OAuth scope is required")
        if type(authorization_response_iss_parameter_supported) is not bool:
            raise ValueError("authorization response issuer capability must be boolean")
        self._transactions = transaction_store
        self._vault = credential_vault
        self._transport = transport
        self._identity_verifier = identity_verifier
        self._provider_id = provider_id
        self._account_id = account_id
        self._client_id = client_id
        self._authorization_endpoint = authorization_endpoint
        self._token_endpoint = token_endpoint
        self._allowed_authorization_hosts = tuple(allowed_authorization_hosts)
        self._redirect_uri = redirect_uri
        self._issuer = issuer
        self._resource = resource
        self._scopes = tuple(scopes)
        self._oidc_verifier = oidc_verifier
        if oidc_verifier is not None and not callable(getattr(oidc_verifier, "verify", None)):
            raise TypeError("a trusted OIDC ID-token verifier is required")
        self._authorization_scopes = tuple(dict.fromkeys((*self._scopes, *(("openid",) if oidc_verifier is not None else ()))))
        self._require_response_issuer = authorization_response_iss_parameter_supported

    @property
    def provider_id(self) -> str:
        return self._provider_id

    @property
    def account_id(self) -> str:
        return self._account_id

    @property
    def authorization_scopes(self) -> tuple[str, ...]:
        return self._authorization_scopes

    def exchange_refresh_token(self, *, refresh_token: str, requested_scopes=None) -> dict:
        """Exchange one refresh token using this provider's pinned transport/config.

        This method never retries. Callers must durably fence the attempt before
        invoking it and quarantine ambiguous transport or persistence outcomes.
        """
        if not isinstance(refresh_token, str) or not 1 <= len(refresh_token) <= 8192:
            raise OAuthAuthorizationServiceError("invalid_refresh_token")
        scope_ceiling = self._authorization_scopes if requested_scopes is None else tuple(requested_scopes)
        if (not scope_ceiling or len(scope_ceiling) > 64
                or not set(scope_ceiling).issubset(set(self._authorization_scopes))):
            raise OAuthAuthorizationServiceError("invalid_refresh_scopes")
        try:
            document = self._transport.request_form(
                self._token_endpoint,
                fields={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": self._client_id,
                },
            )
            grant = validate_oauth_token_response(
                document,
                requested_scopes=scope_ceiling,
                expected_issuer=self._issuer,
                expected_resource=self._resource,
            )
            if grant.id_token is not None:
                raise OAuthAuthorizationServiceError("unexpected_oidc_identity_token")
            self._identity_verifier.verify(access_token=grant.access_token)
            return {
                "access_token": grant.access_token,
                "refresh_token": grant.refresh_token,
                "expires_at": grant.expires_at,
                "scopes": grant.granted_scopes,
            }
        except Exception:
            raise OAuthAuthorizationServiceError("refresh_exchange_failed") from None

    def begin(self, *, owner_id: str, session_id: str) -> dict:
        """Create an owner/session-bound, short-lived S256 authorization request."""
        oidc_nonce = secrets.token_urlsafe(32) if self._oidc_verifier is not None else None
        request = create_pkce_authorization_request(
            authorization_endpoint=self._authorization_endpoint,
            allowed_authorization_hosts=self._allowed_authorization_hosts,
            client_id=self._client_id,
            redirect_uri=self._redirect_uri,
            scopes=self._authorization_scopes,
            resource=self._resource,
            oidc_nonce=oidc_nonce,
        )
        try:
            expires_at = self._transactions.create(
                state=request.state,
                code_verifier=request.code_verifier,
                owner_id=owner_id,
                session_id=session_id,
                redirect_uri=request.redirect_uri,
                issuer=self._issuer,
                resource=self._resource,
                ttl_seconds=600,
                oidc_nonce=oidc_nonce,
            )
        except Exception:
            raise OAuthAuthorizationServiceError("authorization_transaction_creation_failed") from None
        return {"authorization_url": request.authorization_url, "expires_at": expires_at}

    @staticmethod
    def _callback_state(callback_url: str) -> str:
        if not isinstance(callback_url, str) or len(callback_url) > 8192:
            raise OAuthAuthorizationServiceError("invalid_callback")
        try:
            fields = parse_qs(
                urlsplit(callback_url).query,
                keep_blank_values=True,
                strict_parsing=True,
                max_num_fields=16,
            )
        except (ValueError, UnicodeError):
            raise OAuthAuthorizationServiceError("invalid_callback") from None
        values = fields.get("state", [])
        if len(values) != 1 or not values[0] or len(values[0]) > 256:
            raise OAuthAuthorizationServiceError("invalid_callback_state")
        return values[0]

    def complete(self, *, owner_id: str, session_id: str, callback_url: str) -> dict:
        """Validate, atomically consume, exchange once, and persist a token grant."""
        state = self._callback_state(callback_url)
        try:
            validate_oauth_authorization_callback(
                callback_url=callback_url,
                expected_redirect_uri=self._redirect_uri,
                expected_state=state,
                expected_issuer=self._issuer,
                require_issuer=self._require_response_issuer,
            )
            transaction = self._transactions.consume(
                state=state, owner_id=owner_id, session_id=session_id,
            )
        except Exception:
            raise OAuthAuthorizationServiceError("authorization_callback_rejected") from None

        if (
            transaction.redirect_uri != self._redirect_uri
            or transaction.issuer != self._issuer
            or transaction.resource != self._resource
        ):
            raise OAuthAuthorizationServiceError("authorization_transaction_context_mismatch")

        try:
            callback = validate_oauth_authorization_callback(
                callback_url=callback_url,
                expected_redirect_uri=transaction.redirect_uri,
                expected_state=transaction.state,
                expected_issuer=transaction.issuer,
                require_issuer=self._require_response_issuer,
            )
            # Authorization codes are single-use. Never retry an ambiguous exchange.
            document = self._transport.request_form(
                self._token_endpoint,
                fields={
                    "grant_type": "authorization_code",
                    "code": callback.code,
                    "redirect_uri": transaction.redirect_uri,
                    "code_verifier": transaction.code_verifier,
                    "client_id": self._client_id,
                },
            )
            grant = validate_oauth_token_response(
                document,
                requested_scopes=self._authorization_scopes,
                expected_issuer=transaction.issuer,
                expected_resource=transaction.resource,
            )
            # OIDC grants are verified against the nonce stored in the consumed,
            # owner/session-bound transaction before any credential is persisted.
            if self._oidc_verifier is not None:
                if "openid" not in grant.granted_scopes:
                    raise OAuthAuthorizationServiceError("oidc_scope_not_granted")
                if grant.id_token is None or transaction.oidc_nonce is None:
                    raise OAuthAuthorizationServiceError("oidc_identity_token_missing")
                self._oidc_verifier.verify(
                    id_token=grant.id_token,
                    expected_nonce=transaction.oidc_nonce,
                    access_token=grant.access_token,
                )
            elif grant.id_token is not None:
                raise OAuthAuthorizationServiceError("unexpected_oidc_identity_token")
            # Bind this authorization grant to the provider account selected by
            # trusted host configuration before persisting any credential.
            self._identity_verifier.verify(access_token=grant.access_token)
            version = self._vault.store(
                owner_id=owner_id,
                provider_id=self._provider_id,
                account_id=self._account_id,
                access_token=grant.access_token,
                refresh_token=grant.refresh_token,
                expires_at=grant.expires_at,
                scopes=grant.granted_scopes,
            )
        except Exception:
            raise OAuthAuthorizationServiceError("authorization_exchange_failed") from None

        return {
            "provider_id": self._provider_id,
            "account_id": self._account_id,
            "expires_at": grant.expires_at,
            "scopes": grant.granted_scopes,
            "credential_version": version,
        }

    def discard_unregistered_grant(
        self, *, owner_id: str, account_id: str, credential_version: int,
    ) -> bool:
        """Compensate a registry failure without deleting a newer credential generation."""
        if type(credential_version) is not int or credential_version < 1:
            raise OAuthAuthorizationServiceError("invalid_credential_generation")
        try:
            return bool(self._vault.disconnect(
                owner_id=owner_id, provider_id=self._provider_id,
                account_id=account_id, expected_version=credential_version,
            ))
        except Exception:
            raise OAuthAuthorizationServiceError("credential_compensation_failed") from None
