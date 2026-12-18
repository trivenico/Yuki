"""Fenced, evidence-backed local OAuth erasure with no blind revocation retries."""
from __future__ import annotations

import hashlib
from typing import Any

from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_credential_vault import SQLiteOAuthCredentialVault
from core.oauth_erasure_state import OAuthOwnerErasureError, request_key


class OAuthErasureError(RuntimeError):
    """A local OAuth erasure stage failed closed."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class OAuthErasureService:
    """Revoke remote grants first, then delete local tokens and connection metadata.

    The revoker is a trusted host-supplied provider adapter. An attempted,
    ambiguous, unsupported or failed remote revocation is journaled and is
    never retried automatically. Local token deletion is withheld until every
    known account has a confirmed, redacted provider receipt.
    """

    MAX_ACCOUNTS = 1000

    def __init__(
        self,
        registry: SQLiteOAuthConnectionRegistry,
        vault: SQLiteOAuthCredentialVault,
        *,
        work_fence_store: Any,
        revoker=None,
    ):
        if not isinstance(registry, SQLiteOAuthConnectionRegistry):
            raise TypeError("oauth_registry_required")
        if not isinstance(vault, SQLiteOAuthCredentialVault):
            raise TypeError("oauth_credential_vault_required")
        if not callable(getattr(work_fence_store, "is_owner_work_fenced", None)):
            raise TypeError("trusted_owner_work_fence_store_required")
        if revoker is not None and not callable(revoker):
            raise TypeError("oauth_revoker_must_be_callable")
        registry.bind_owner_work_fence_store(work_fence_store)
        vault.bind_owner_work_fence_store(work_fence_store)
        self.registry = registry
        self.vault = vault
        self.work_fence_store = work_fence_store
        self.revoker = revoker

    def _require_fence(self, owner_id: str, request_id: str) -> None:
        fence_unavailable = False
        try:
            fenced = self.work_fence_store.is_owner_work_fenced(
                owner_id=owner_id, request_id=request_id,
            )
        except Exception:
            fence_unavailable = True
        if fence_unavailable:
            raise OAuthErasureError("oauth_owner_work_fence_unavailable")
        if fenced is not True:
            raise OAuthErasureError("matching_owner_work_fence_required")

    @staticmethod
    def _receipt(
        value: Any, *, owner_id: str, provider_id: str, account_id: str,
        credential=None,
    ) -> bool:
        if (not isinstance(value, str) or not value.startswith("oauth-revocation:")
                or not 1 < len(value) <= 500
                or not all(ch.isascii() and (ch.isalnum() or ch in "._:-") for ch in value)
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
            return False
        sensitive_ids = (owner_id, provider_id, account_id)
        if any(isinstance(item, str) and len(item) >= 6 and item in value
               for item in sensitive_ids):
            return False
        if credential is not None:
            sensitive_tokens = (credential.access_token, credential.refresh_token)
            if any(isinstance(item, str) and len(item) >= 8 and item in value
                   for item in sensitive_tokens):
                return False
        return True

    def erase_owner(self, owner_id: str, *, request_id: str) -> dict:
        owner = self.registry._identifier(owner_id, "owner_id")
        self.vault._identifier(owner, "owner_id")
        request_key(request_id)
        self._require_fence(owner, request_id)

        # Persist both write fences before reading tokens or calling providers.
        # A crash between stores is recoverable: the same request can finish the
        # missing fence, while a different request is rejected by either store.
        owner_already_erasing = False
        tombstone_persistence_failed = False
        try:
            self.registry.begin_owner_erasure(owner_id=owner, request_id=request_id)
            self.vault.begin_owner_erasure(owner_id=owner, request_id=request_id)
        except OAuthOwnerErasureError:
            owner_already_erasing = True
        except Exception:
            # Leave the handler before raising so adapter exception details are
            # not retained as __context__ on the public erasure error. A partial
            # tombstone remains fail-closed and requires the same request to be
            # reconciled; do not attempt to undo the first store's fence.
            tombstone_persistence_failed = True
        if owner_already_erasing:
            raise OAuthErasureError("oauth_owner_already_erasing")
        if tombstone_persistence_failed:
            raise OAuthErasureError("oauth_erasure_tombstone_persistence_failed")

        request_digest = request_key(request_id)
        registry_state = self.registry.owner_erasure_state(owner_id=owner)
        vault_state = self.vault.owner_erasure_state(owner_id=owner)
        if (registry_state is None or vault_state is None
                or registry_state[0] != request_digest or vault_state[0] != request_digest):
            raise OAuthErasureError("oauth_erasure_fence_persistence_failed")

        # Preserve non-secret key IDs before local credential rows are deleted.
        # This inventory is consumed by the later encryption_keys stage.
        key_inventory_failed = False
        try:
            self.vault.capture_owner_key_references(owner_id=owner, request_id=request_id)
        except Exception:
            key_inventory_failed = True
        if key_inventory_failed:
            raise OAuthErasureError("oauth_key_inventory_capture_failed")

        connections = self.registry.list_for_owner(owner_id=owner, limit=self.MAX_ACCOUNTS + 1)
        credentials = self.vault.list_accounts(owner_id=owner, limit=self.MAX_ACCOUNTS + 1)
        if len(connections) > self.MAX_ACCOUNTS or len(credentials) > self.MAX_ACCOUNTS:
            raise OAuthErasureError("oauth_account_limit_exceeded")

        # A completed local tombstone with rows still present is corruption, not
        # an invitation to silently erase data created after completion.
        if ((registry_state[1] == "completed" and connections)
                or (vault_state[1] == "completed" and credentials)):
            raise OAuthErasureError("oauth_records_reappeared_after_erasure")

        account_keys = {
            (record.provider_id, record.account_id) for record in connections
        }
        account_keys.update(
            (record["provider_id"], record["account_id"]) for record in credentials
        )
        for provider_id, account_id in sorted(account_keys):
            journal_conflict = False
            try:
                attempt = self.registry.get_erasure_attempt(
                    owner_id=owner, provider_id=provider_id,
                    account_id=account_id, request_id=request_id,
                )
            except ValueError:
                journal_conflict = True
            if journal_conflict:
                raise OAuthErasureError("oauth_revocation_journal_conflict")
            if attempt is not None:
                if attempt["status"] == "confirmed" and self._receipt(attempt["receipt_ref"], owner_id=owner, provider_id=provider_id, account_id=account_id):
                    continue
                # 'attempting' may mean the remote provider revoked successfully
                # just before a crash. Never repeat that call without an operator
                # reconciling the provider's state.
                raise OAuthErasureError("oauth_remote_revocation_requires_operator_review")

            credential = self.vault.get(
                owner_id=owner, provider_id=provider_id, account_id=account_id,
            )
            if credential is None:
                raise OAuthErasureError("oauth_credential_missing_for_remote_revocation")
            if self.revoker is None:
                raise OAuthErasureError("oauth_revocation_adapter_unavailable")

            attempt = self.registry.begin_erasure_attempt(
                owner_id=owner, provider_id=provider_id,
                account_id=account_id, request_id=request_id,
            )
            if attempt["status"] != "attempting" or attempt.get("created") is not True:
                if attempt["status"] == "confirmed" and self._receipt(
                    attempt["receipt_ref"], owner_id=owner,
                    provider_id=provider_id, account_id=account_id,
                ):
                    continue
                raise OAuthErasureError("oauth_remote_revocation_requires_operator_review")
            revocation_ambiguous = False
            try:
                response = self.revoker(credential)
            except Exception:
                revocation_ambiguous = True
            if revocation_ambiguous:
                self.registry.finish_erasure_attempt(
                    owner_id=owner, provider_id=provider_id, account_id=account_id,
                    request_id=request_id, status="ambiguous",
                )
                # Raise after leaving the provider exception handler so raw
                # provider details and token-bearing context are not retained.
                raise OAuthErasureError("oauth_remote_revocation_ambiguous")

            status = response.get("status") if isinstance(response, dict) else None
            receipt_ref = response.get("receipt_ref") if isinstance(response, dict) else None
            if status == "revoked" and self._receipt(receipt_ref, owner_id=owner, provider_id=provider_id, account_id=account_id, credential=credential):
                self.registry.finish_erasure_attempt(
                    owner_id=owner, provider_id=provider_id, account_id=account_id,
                    request_id=request_id, status="confirmed", receipt_ref=receipt_ref,
                )
                continue
            final_status = status if status in {"unsupported", "failed", "ambiguous"} else "ambiguous"
            safe_receipt = receipt_ref if self._receipt(
                receipt_ref, owner_id=owner, provider_id=provider_id,
                account_id=account_id, credential=credential,
            ) else None
            self.registry.finish_erasure_attempt(
                owner_id=owner, provider_id=provider_id, account_id=account_id,
                request_id=request_id, status=final_status, receipt_ref=safe_receipt,
            )
            raise OAuthErasureError("oauth_remote_revocation_not_confirmed")

        self._require_fence(owner, request_id)
        # The two local stores are separate databases. The durable remote journal
        # makes this sequence retryable without repeating confirmed provider calls.
        credential_rows_deleted = self.vault.delete_owner(owner_id=owner, request_id=request_id)
        connection_rows_deleted = self.registry.delete_owner(owner_id=owner, request_id=request_id)
        if (self.vault.list_accounts(owner_id=owner, limit=self.MAX_ACCOUNTS + 1)
                or self.registry.list_for_owner(owner_id=owner, limit=self.MAX_ACCOUNTS + 1)):
            raise OAuthErasureError("oauth_local_deletion_verification_failed")

        self.vault.complete_owner_erasure(owner_id=owner, request_id=request_id)
        self.registry.complete_owner_erasure(owner_id=owner, request_id=request_id)
        registry_state = self.registry.owner_erasure_state(owner_id=owner)
        vault_state = self.vault.owner_erasure_state(owner_id=owner)
        if (registry_state is None or vault_state is None
                or registry_state[0] != request_digest or vault_state[0] != request_digest
                or registry_state[1] != "completed" or vault_state[1] != "completed"):
            raise OAuthErasureError("oauth_owner_tombstone_verification_failed")

        owner_digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        return {
            "verified": True,
            "remote_revocations_confirmed": self.registry.count_confirmed_erasure_attempts(
                owner_id=owner, request_id=request_id,
            ),
            "credential_rows_deleted": credential_rows_deleted,
            "connection_rows_deleted": connection_rows_deleted,
            "owner_tombstones_persisted": True,
            "local_credentials_deleted": True,
            "connection_metadata_deleted": True,
            "evidence_ref": f"oauth-erasure:{owner_digest[:16]}:{request_digest[:16]}",
        }
