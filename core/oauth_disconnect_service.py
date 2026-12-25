"""Owner-initiated OAuth revocation and local credential disconnect.

Remote revocation is single-attempt. Local deletion is compare-and-delete fenced
by the credential version observed before provider I/O, so a concurrent
re-authorization cannot be deleted by a stale disconnect request.
"""
from __future__ import annotations


class OAuthDisconnectError(RuntimeError):
    """Stable, non-sensitive disconnect failure with a machine-readable code."""

    def __init__(self, code: str):
        if not isinstance(code, str) or not code or len(code) > 96:
            raise ValueError("disconnect error code is invalid")
        self.code = code
        super().__init__(code)


class OAuthDisconnectService:
    def __init__(
        self, *, credential_vault, transport, provider_id: str,
        client_id: str, revocation_endpoint: str | None = None,
    ):
        if not callable(getattr(credential_vault, "get", None)) or not callable(
            getattr(credential_vault, "disconnect", None)
        ):
            raise TypeError("an encrypted credential vault with disconnect support is required")
        if revocation_endpoint is not None and not callable(
            getattr(transport, "request_form_status", None)
        ):
            raise TypeError("a pinned OAuth revocation transport is required")
        for label, value in {"provider_id": provider_id, "client_id": client_id}.items():
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError("trusted OAuth disconnect configuration is incomplete")
        if revocation_endpoint is not None and (
            not isinstance(revocation_endpoint, str) or not revocation_endpoint.strip()
            or len(revocation_endpoint) > 2048
        ):
            raise ValueError("revocation_endpoint is invalid")
        self._vault = credential_vault
        self._transport = transport
        self._provider_id = provider_id
        self._client_id = client_id
        self._revocation_endpoint = revocation_endpoint

    def disconnect(self, *, owner_id: str, account_id: str) -> dict:
        try:
            credential = self._vault.get(
                owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
            )
        except Exception:
            raise OAuthDisconnectError("credential_lookup_failed") from None

        # A missing credential is not permission to delete by identity alone:
        # a new grant may be stored between lookup and a blind DELETE.
        if credential is None:
            return {
                "provider_id": self._provider_id,
                "account_id": account_id,
                "disconnected": False,
                "revocation_attempted": False,
                "remote_revoked": False,
            }

        expected_version = getattr(credential, "version", None)
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthDisconnectError("credential_version_unavailable")

        remote_revoked = False
        revocation_attempted = False
        if self._revocation_endpoint is not None:
            revocation_attempted = True
            try:
                status = self._transport.request_form_status(
                    self._revocation_endpoint,
                    fields={
                        "token": credential.refresh_token or credential.access_token,
                        "token_type_hint": "refresh_token" if credential.refresh_token else "access_token",
                        "client_id": self._client_id,
                    },
                )
                # A transport must explicitly return an HTTP 2xx status. A
                # malformed result is not evidence of successful revocation.
                remote_revoked = type(status) is int and 200 <= status < 300
            except Exception:
                # Do not retry an ambiguous revocation request. Local deletion
                # remains mandatory, but is fenced to the observed generation.
                remote_revoked = False

        try:
            disconnected = self._vault.disconnect(
                owner_id=owner_id,
                provider_id=self._provider_id,
                account_id=account_id,
                expected_version=expected_version,
            )
        except Exception:
            raise OAuthDisconnectError("local_credential_disconnect_failed") from None

        if not disconnected:
            # A credential existed at the start of this operation. If its
            # version-fenced delete did not remove that exact row, another
            # disconnect/refresh/reconnect won the race; never report success.
            raise OAuthDisconnectError("credential_changed_during_disconnect")

        return {
            "provider_id": self._provider_id,
            "account_id": account_id,
            "disconnected": bool(disconnected),
            "revocation_attempted": revocation_attempted,
            "remote_revoked": remote_revoked,
        }
