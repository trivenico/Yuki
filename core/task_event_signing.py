"""Ed25519 task-event signing with host-held private keys and pinned public trust.

The key provider stores private material only in an OS credential store. Public keys
must be provisioned to the verifier through a separate trusted host configuration;
the verifier never learns trust from the mutable task database.
"""
from __future__ import annotations

import base64
import re
import secrets
import sys
import threading
from typing import Protocol

from core.task_event_checkpoint_archive import (
    TaskEventCheckpointSigner,
    TaskEventCheckpointVerifier,
)


class TaskEventKeyStoreError(RuntimeError):
    """Sanitized task-event key-store failure."""


class PasswordBackend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...


def _crypto():
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey, Ed25519PublicKey,
        )
        return serialization, Ed25519PrivateKey, Ed25519PublicKey
    except ImportError:
        raise TaskEventKeyStoreError(
            "ed25519_support_unavailable_install_production_storage_extra"
        ) from None


class OSKeyringTaskEventKeyProvider:
    """Explicit Ed25519 key lifecycle backed by a native OS credential store.

    Initialization is a one-time operator action. Interrupted initialization is
    never repaired automatically, and key deletion/rotation is deliberately absent.
    """

    _LOCK = threading.RLock()

    def __init__(
        self, *, service_name: str = "yuki", key_id: str = "task-event-ed25519-v1",
        backend: PasswordBackend | None = None,
    ):
        if not isinstance(service_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", service_name):
            raise ValueError("task_event_key_service_invalid")
        if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", key_id):
            raise ValueError("task_event_key_id_invalid")
        self.key_id = key_id
        self._service = service_name + ".yuki.task-event-signing"
        self._backend = backend if backend is not None else self._native_backend()
        self._private_name = "ed25519.private." + key_id
        self._public_name = "ed25519.public." + key_id
        self._state_name = "provider.state." + key_id

    @staticmethod
    def _native_backend():
        try:
            import keyring
            if sys.platform == "win32":
                from keyring.backends.Windows import WinVaultKeyring
                backend, expected = WinVaultKeyring(), "keyring.backends.Windows"
            elif sys.platform == "darwin":
                from keyring.backends.macOS import Keyring
                backend, expected = Keyring(), "keyring.backends.macOS"
            elif sys.platform.startswith("linux"):
                from keyring.backends.SecretService import Keyring
                backend, expected = Keyring(), "keyring.backends.SecretService"
            else:
                raise TaskEventKeyStoreError("unsupported_os_credential_store")
            if (not backend.__class__.__module__.startswith(expected)
                    or not isinstance(backend.priority, (int, float))
                    or backend.priority <= 0):
                raise TaskEventKeyStoreError("os_credential_store_unavailable")
            return backend
        except TaskEventKeyStoreError:
            raise
        except Exception:
            raise TaskEventKeyStoreError("os_credential_store_unavailable") from None

    def _get(self, name: str) -> str | None:
        try:
            return self._backend.get_password(self._service, name)
        except Exception:
            raise TaskEventKeyStoreError("os_credential_store_read_failed") from None

    def _set(self, name: str, value: str) -> None:
        try:
            self._backend.set_password(self._service, name, value)
        except Exception:
            raise TaskEventKeyStoreError("os_credential_store_write_failed") from None

    def initialize(self) -> str:
        """Create the signing key once; return its public key for out-of-band pinning."""
        serialization, PrivateKey, _ = _crypto()
        with self._LOCK:
            state = self._get(self._state_name)
            if state == "ready":
                return self.export_public_key()
            if state is not None:
                raise TaskEventKeyStoreError("task_event_key_initialization_incomplete")
            if self._get(self._private_name) is not None or self._get(self._public_name) is not None:
                raise TaskEventKeyStoreError("task_event_key_state_conflict")
            self._set(self._state_name, "initializing")
            private = PrivateKey.generate()
            private_raw = private.private_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PrivateFormat.Raw,
                encryption_algorithm=serialization.NoEncryption(),
            )
            public_raw = private.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
            self._set(self._private_name, base64.b64encode(private_raw).decode("ascii"))
            self._set(self._public_name, base64.b64encode(public_raw).decode("ascii"))
            self._set(self._state_name, "ready")
            return public_raw

    def _require_ready(self) -> None:
        if self._get(self._state_name) != "ready":
            raise TaskEventKeyStoreError("task_event_key_provider_not_initialized")

    def export_public_key(self) -> bytes:
        with self._LOCK:
            self._require_ready()
            try:
                raw = base64.b64decode(self._get(self._public_name), validate=True)
                if len(raw) != 32:
                    raise ValueError
                return raw
            except Exception:
                raise TaskEventKeyStoreError("task_event_public_key_unavailable") from None

    def load_private_key(self):
        _, PrivateKey, _ = _crypto()
        with self._LOCK:
            self._require_ready()
            try:
                raw = base64.b64decode(self._get(self._private_name), validate=True)
                if len(raw) != 32:
                    raise ValueError
                return PrivateKey.from_private_bytes(raw)
            except Exception:
                raise TaskEventKeyStoreError("task_event_private_key_unavailable") from None


class OSKeyringEd25519Signer(TaskEventCheckpointSigner):
    def __init__(self, *, provider: OSKeyringTaskEventKeyProvider):
        if not isinstance(provider, OSKeyringTaskEventKeyProvider):
            raise TypeError("task_event_key_provider_invalid")
        self.provider = provider
        self.key_id = provider.key_id

    def sign(self, payload: bytes) -> bytes:
        if not isinstance(payload, bytes):
            raise TypeError("task_event_signing_payload_invalid")
        try:
            return self.provider.load_private_key().sign(payload)
        except TaskEventKeyStoreError:
            raise
        except Exception:
            raise TaskEventKeyStoreError("task_event_signing_failed") from None


class PinnedEd25519Verifier(TaskEventCheckpointVerifier):
    """Verify signatures only against public keys pinned by trusted host configuration."""

    def __init__(self, *, trusted_public_keys: dict[str, bytes]):
        if not isinstance(trusted_public_keys, dict) or not trusted_public_keys:
            raise ValueError("task_event_trust_store_empty")
        _, _, PublicKey = _crypto()
        validated = {}
        for key_id, raw in trusted_public_keys.items():
            if (not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", key_id)
                    or not isinstance(raw, bytes) or len(raw) != 32):
                raise ValueError("task_event_trust_store_entry_invalid")
            validated[key_id] = PublicKey.from_public_bytes(raw)
        self._keys = validated

    def verify(self, *, key_id: str, payload: bytes, signature: bytes) -> bool:
        if not isinstance(payload, bytes) or not isinstance(signature, bytes):
            return False
        key = self._keys.get(key_id)
        if key is None:
            return False
        try:
            key.verify(signature, payload)
            return True
        except Exception:
            return False


__all__ = [
    "OSKeyringEd25519Signer",
    "OSKeyringTaskEventKeyProvider",
    "PinnedEd25519Verifier",
    "TaskEventKeyStoreError",
]
