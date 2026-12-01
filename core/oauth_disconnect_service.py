"""Owner-initiated OAuth revocation and local credential disconnect.

The vault persists a no-replay boundary before provider I/O. Known outcomes may
complete local deletion on retry; ambiguous outcomes keep the credential
unavailable and require trusted operator resolution. Revocation is never replayed
automatically after an ambiguous provider request.
"""
from __future__ import annotations

import re


class OAuthDisconnectError(RuntimeError):
    """Stable, non-sensitive disconnect failure."""


class OAuthDisconnectService:
    def __init__(
        self, *, credential_vault, transport, provider_id: str,
        client_id: str, revocation_endpoint: str | None = None,
    ):
        required_vault_methods = (
            "get", "get_for_disconnect", "get_disconnect_operation", "begin_disconnect",
            "mark_disconnect_outcome_unknown", "record_disconnect_outcome",
            "finish_disconnect",
        )
        if any(not callable(getattr(credential_vault, name, None))
               for name in required_vault_methods):
            raise TypeError("an encrypted credential vault with durable disconnect support is required")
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

    def disconnect(self, *, owner_id: str, account_id: str,
                   expected_credential_generation: str) -> dict:
        if not isinstance(expected_credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_credential_generation):
            raise OAuthDisconnectError("credential_generation_required")
        try:
            credential = self._vault.get(
                owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
            )
            operation = self._vault.get_disconnect_operation(
                owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
            )
            if operation is not None and (
                operation.get("credential_generation") != expected_credential_generation
            ):
                return {
                    "provider_id": self._provider_id, "account_id": account_id,
                    "disconnected": False, "revocation_attempted": False,
                    "remote_revoked": False,
                }
            if credential is None and operation is not None and operation.get("state") in (
                "pending", "remote_result_recorded"
            ):
                credential = self._vault.get_for_disconnect(
                    owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                    expected_version=operation["credential_version"],
                    credential_generation=expected_credential_generation,
                )
        except Exception:
            raise OAuthDisconnectError("credential_lookup_failed") from None

        if credential is None:
            remote_outcome = operation.get("remote_outcome") if operation else "not_attempted"
            operation_state = operation.get("state") if operation else None
            return {
                "provider_id": self._provider_id, "account_id": account_id,
                "disconnected": operation is None or operation_state in (
                    "outcome_unknown", "local_deleted"
                ),
                "local_credential_deleted": operation is None or operation_state == "local_deleted",
                "revocation_attempted": remote_outcome != "not_attempted",
                "remote_revoked": remote_outcome == "succeeded",
            }
        if credential.credential_generation != expected_credential_generation:
            return {
                "provider_id": self._provider_id, "account_id": account_id,
                "disconnected": False, "revocation_attempted": False,
                "remote_revoked": False,
            }

        expected_version = operation["credential_version"] if operation else credential.version
        if operation is not None and operation.get("credential_version") != expected_version:
            return {
                "provider_id": self._provider_id, "account_id": account_id,
                "disconnected": False, "revocation_attempted": False,
                "remote_revoked": False,
            }

        if operation is None:
            try:
                claimed = self._vault.begin_disconnect(
                    owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                    expected_version=expected_version,
                    credential_generation=expected_credential_generation,
                )
                if not claimed:
                    operation = self._vault.get_disconnect_operation(
                        owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                    )
                    if operation is None:
                        return {
                            "provider_id": self._provider_id, "account_id": account_id,
                            "disconnected": False, "revocation_attempted": False,
                            "remote_revoked": False,
                        }
            except Exception:
                raise OAuthDisconnectError("disconnect_coordination_failed") from None

        # A pending operation is safe to start: the durable no-replay boundary
        # has not yet been crossed. Exactly one concurrent caller can advance it.
        if operation is None or operation.get("state") == "pending":
            if self._revocation_endpoint is None:
                try:
                    recorded = self._vault.record_disconnect_outcome(
                        owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                        expected_version=expected_version,
                        credential_generation=expected_credential_generation,
                        remote_outcome="not_attempted",
                    )
                except Exception:
                    raise OAuthDisconnectError("disconnect_outcome_persistence_failed") from None
                operation = self._vault.get_disconnect_operation(
                    owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                )
            else:
                try:
                    marked = self._vault.mark_disconnect_outcome_unknown(
                        owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                        expected_version=expected_version,
                        credential_generation=expected_credential_generation,
                    )
                except Exception:
                    raise OAuthDisconnectError("disconnect_coordination_failed") from None
                if marked:
                    try:
                        status = self._transport.request_form_status(
                            self._revocation_endpoint,
                            fields={
                                "token": credential.refresh_token or credential.access_token,
                                "token_type_hint": "refresh_token" if credential.refresh_token else "access_token",
                                "client_id": self._client_id,
                            },
                        )
                    except Exception:
                        # The outcome remains unknown. Never replay a POST whose
                        # provider-side effect may have occurred.
                        pass
                    else:
                        # The transport contract returns an HTTP status integer.
                        # Only a well-formed 2xx response confirms revocation;
                        # non-2xx, booleans, and malformed values remain unknown.
                        if type(status) is int and 200 <= status < 300:
                            try:
                                self._vault.record_disconnect_outcome(
                                    owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                                    expected_version=expected_version,
                                    credential_generation=expected_credential_generation,
                                    remote_outcome="succeeded",
                                )
                            except Exception:
                                # The persisted outcome_unknown state prevents replay
                                # after a crash between provider success and this write.
                                pass
                operation = self._vault.get_disconnect_operation(
                    owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                )

        remote_outcome = operation.get("remote_outcome") if operation else "unknown"
        revocation_attempted = remote_outcome != "not_attempted"
        if remote_outcome == "unknown":
            # Normal vault reads are already blocked. Keep the encrypted row
            # until a trusted operator resolves the provider-side outcome.
            return {
                "provider_id": self._provider_id,
                "account_id": account_id,
                "disconnected": True,
                "local_credential_deleted": False,
                "revocation_attempted": revocation_attempted,
                "remote_revoked": False,
            }
        try:
            disconnected = self._vault.finish_disconnect(
                owner_id=owner_id, provider_id=self._provider_id, account_id=account_id,
                expected_version=expected_version,
                credential_generation=expected_credential_generation,
            )
        except Exception:
            raise OAuthDisconnectError("local_credential_disconnect_failed") from None

        return {
            "provider_id": self._provider_id,
            "account_id": account_id,
            "disconnected": bool(disconnected),
            "local_credential_deleted": bool(disconnected),
            "revocation_attempted": revocation_attempted,
            "remote_revoked": remote_outcome == "succeeded",
        }
