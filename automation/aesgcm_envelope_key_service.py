"""AES-256-GCM envelope encryption backed by a revocable per-record key vault.

The vault is host-owned and must provide atomic per-record key creation,
authenticated retrieval, and irreversible/idempotent revocation. This adapter
does not persist DEKs or implement a cloud KMS client.
"""
from __future__ import annotations

import re
import secrets
from typing import Protocol


_KEY_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,511}$")


class PerRecordKeyVault(Protocol):
    """Host KMS/HSM adapter for independently revocable record keys."""

    def create_key(self, *, record_id: str) -> tuple[str, bytes]:
        """Atomically create a globally unique key ref and return its 256-bit DEK."""
    def get_key(self, *, key_ref: str) -> bytes:
        """Return the active DEK; fail after its revocation."""
    def destroy_key(self, *, key_ref: str) -> None:
        """Irreversibly revoke the exact record key; operation must be idempotent."""


class EnvelopeKeyCleanupError(RuntimeError):
    """A newly created DEK could not be revoked after encryption failed.

    The opaque key reference is exposed for an operator's durable incident
    handling; plaintext key material is never attached to the exception.
    """

    def __init__(self, key_ref: str) -> None:
        super().__init__("new per-record key could not be revoked after encryption failure")
        self.key_ref = key_ref


class AESGCMEnvelopeKeyService:
    """EnvelopeKeyService implementation using AES-256-GCM and a host key vault.

    The ciphertext layout is nonce (12 bytes) followed by AES-GCM ciphertext
    and authentication tag (16 bytes minimum). The caller's AAD is authenticated
    but not stored. Cryptography is imported lazily so base Yuki installs do not
    acquire a mandatory dependency; install the production-storage extra.
    """

    NONCE_BYTES = 12
    KEY_BYTES = 32
    TAG_BYTES = 16

    def __init__(self, vault: PerRecordKeyVault) -> None:
        if not all(callable(getattr(vault, name, None))
                   for name in ("create_key", "get_key", "destroy_key")):
            raise TypeError("vault must implement the per-record key lifecycle")
        self.vault = vault

    @staticmethod
    def _aesgcm():
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError as exc:
            raise RuntimeError(
                "AES-GCM envelope encryption requires the production-storage extra"
            ) from exc
        return AESGCM

    @staticmethod
    def _validate_key(key: object) -> bytes:
        if not isinstance(key, bytes) or len(key) != AESGCMEnvelopeKeyService.KEY_BYTES:
            raise ValueError("key vault must return exactly 32 bytes")
        return key

    @staticmethod
    def _validate_aad(aad: object) -> bytes:
        if not isinstance(aad, bytes) or len(aad) > 4096:
            raise ValueError("AAD must be bounded bytes")
        return aad

    def encrypt(self, *, record_id: str, plaintext: bytes, aad: bytes) -> tuple[bytes, str]:
        if not isinstance(record_id, str) or not record_id or len(record_id) > 200:
            raise ValueError("record_id must be bounded non-empty text")
        if not isinstance(plaintext, bytes) or not plaintext or len(plaintext) > 48_000:
            raise ValueError("plaintext must be bounded non-empty bytes")
        aad = self._validate_aad(aad)
        AESGCM = self._aesgcm()
        key_ref, key = self.vault.create_key(record_id=record_id)
        if not isinstance(key_ref, str) or not _KEY_REF.fullmatch(key_ref):
            # The vault contract must guarantee that an invalid response did not
            # create an unaddressable key. There is no safe ref to revoke here.
            raise ValueError("key vault returned an invalid key reference")
        try:
            key = self._validate_key(key)
            nonce = secrets.token_bytes(self.NONCE_BYTES)
            encrypted = AESGCM(key).encrypt(nonce, plaintext, aad)
            return nonce + encrypted, key_ref
        except Exception:
            # Do not leak a live DEK when local encryption fails after creation.
            try:
                self.vault.destroy_key(key_ref=key_ref)
            except Exception as cleanup_error:
                # Never hide a potentially live DEK. The host must capture this
                # opaque reference in its incident/reconciliation channel.
                raise EnvelopeKeyCleanupError(key_ref) from cleanup_error
            raise

    def decrypt(self, *, key_ref: str, ciphertext: bytes, aad: bytes) -> bytes:
        if not isinstance(key_ref, str) or not _KEY_REF.fullmatch(key_ref):
            raise ValueError("key_ref is invalid")
        if not isinstance(ciphertext, bytes) or len(ciphertext) < self.NONCE_BYTES + self.TAG_BYTES:
            raise ValueError("ciphertext is truncated")
        aad = self._validate_aad(aad)
        AESGCM = self._aesgcm()
        key = self._validate_key(self.vault.get_key(key_ref=key_ref))
        nonce, encrypted = ciphertext[:self.NONCE_BYTES], ciphertext[self.NONCE_BYTES:]
        # Invalid tags, wrong AAD, and revoked keys deliberately fail closed.
        return AESGCM(key).decrypt(nonce, encrypted, aad)

    def destroy(self, *, key_ref: str) -> None:
        if not isinstance(key_ref, str) or not _KEY_REF.fullmatch(key_ref):
            raise ValueError("key_ref is invalid")
        self.vault.destroy_key(key_ref=key_ref)
