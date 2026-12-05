"""Windows Credential Manager storage for Ed25519 device signing keys.

Private keys are generated on the client and stored only in the explicitly
selected Windows Credential Manager backend. This module never exports private
key bytes through its public API; callers receive a signer callback.
"""
from __future__ import annotations

import base64
import re
import secrets
import sys
import threading
from functools import wraps
from typing import Protocol, Callable

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:  # pragma: no cover - exercised on minimal installations
    serialization = None
    Ed25519PrivateKey = None


class DeviceSigningKeyStoreError(RuntimeError):
    """Stable, non-sensitive device signing-key storage failure."""


class CredentialBackend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


def _serialized(method):
    """Serialize credential lifecycle operations within this process."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped


class WindowsDeviceSigningKeyStore:
    """Generate, persist, bind and use device keys via Windows Credential Manager.

    A pending key is stored before network enrollment, so a process crash cannot
    leave an enrolled device without its private key. Binding writes and verifies
    the device-scoped credential before deleting the pending credential.
    """

    _PREFIX = "device.ed25519."
    _PENDING_POINTER = "device.ed25519.pending.current"
    _BOUND_PREFIX = "device.ed25519.bound."
    _PENDING = re.compile(r"pending_[0-9a-f]{32}")
    _DEVICE = re.compile(r"dev_[0-9a-f]{32}")

    def __init__(
        self, *, service_name: str = "Yuki.DeviceSigning",
        backend: CredentialBackend | None = None,
    ) -> None:
        if not isinstance(service_name, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", service_name):
            raise ValueError("invalid_credential_service_name")
        if Ed25519PrivateKey is None:
            raise DeviceSigningKeyStoreError("cryptography_dependency_unavailable")
        if backend is None:
            if sys.platform != "win32":
                raise DeviceSigningKeyStoreError("windows_credential_manager_required")
            try:
                from keyring.backends.Windows import WinVaultKeyring
                backend = WinVaultKeyring()
                if not backend.__class__.__module__.startswith("keyring.backends.Windows"):
                    raise DeviceSigningKeyStoreError("unexpected_credential_backend")
                if backend.priority <= 0:
                    raise DeviceSigningKeyStoreError("windows_credential_manager_unavailable")
            except DeviceSigningKeyStoreError:
                raise
            except Exception:
                raise DeviceSigningKeyStoreError("windows_credential_manager_unavailable") from None
        self._service = service_name
        self._backend = backend
        self._lock = threading.RLock()

    def _get(self, name: str) -> str | None:
        try:
            return self._backend.get_password(self._service, name)
        except Exception:
            raise DeviceSigningKeyStoreError("credential_read_failed") from None

    def _set(self, name: str, value: str) -> None:
        try:
            self._backend.set_password(self._service, name, value)
        except Exception:
            raise DeviceSigningKeyStoreError("credential_write_failed") from None

    def _delete(self, name: str) -> None:
        try:
            self._backend.delete_password(self._service, name)
        except Exception:
            raise DeviceSigningKeyStoreError("credential_delete_failed") from None

    @staticmethod
    def _encode_private(private_key) -> str:
        raw = private_key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        return base64.b64encode(raw).decode("ascii")

    @staticmethod
    def _decode_private(encoded: str):
        try:
            raw = base64.b64decode(encoded, validate=True)
            if len(raw) != 32:
                raise ValueError
            return Ed25519PrivateKey.from_private_bytes(raw)
        except Exception:
            raise DeviceSigningKeyStoreError("credential_key_invalid") from None

    @_serialized
    def create_pending_key(self) -> tuple[str, bytes]:
        """Generate and persist a key; return opaque pending handle and raw public key."""
        current = self._get(self._PENDING_POINTER)
        if current is not None:
            if not isinstance(current, str) or not self._PENDING.fullmatch(current):
                raise DeviceSigningKeyStoreError("pending_key_pointer_invalid")
            raise DeviceSigningKeyStoreError("pending_enrollment_already_in_progress")
        pending_id = "pending_" + secrets.token_hex(16)
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        credential_name = self._PREFIX + pending_id
        self._set(credential_name, self._encode_private(private_key))
        # Read-after-write catches backend failures before a pairing request is sent.
        self._decode_private(self._get(credential_name) or "")
        try:
            self._set(self._PENDING_POINTER, pending_id)
            if self._get(self._PENDING_POINTER) != pending_id:
                raise DeviceSigningKeyStoreError("pending_key_pointer_verification_failed")
        except Exception:
            try:
                self._delete(credential_name)
            except Exception:
                pass
            raise
        return pending_id, public_key

    @_serialized
    def recover_pending_key(self) -> tuple[str, bytes] | None:
        """Recover the outstanding enrollment handle after an app restart."""
        pending_id = self._get(self._PENDING_POINTER)
        if pending_id is None:
            return None
        if not isinstance(pending_id, str) or not self._PENDING.fullmatch(pending_id):
            raise DeviceSigningKeyStoreError("pending_key_pointer_invalid")
        encoded = self._get(self._PREFIX + pending_id)
        if encoded is None:
            # A crash during explicit cleanup may leave only the non-secret pointer.
            self._delete(self._PENDING_POINTER)
            return None
        private_key = self._decode_private(encoded)
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return pending_id, public_key

    @_serialized
    def bind_device(self, pending_id: str, device_id: str) -> None:
        """Move a pending key to its server-issued device identity without losing it."""
        if not isinstance(pending_id, str) or not self._PENDING.fullmatch(pending_id):
            raise ValueError("invalid_pending_key_reference")
        if not isinstance(device_id, str) or not self._DEVICE.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        pending_name = self._PREFIX + pending_id
        device_name = self._PREFIX + device_id
        encoded = self._get(pending_name)
        if encoded is None:
            # Retry only when a durable receipt proves this exact binding.
            bound_device = self._get(self._BOUND_PREFIX + pending_id)
            existing = self._get(device_name)
            if bound_device == device_id and existing is not None:
                self._decode_private(existing)
                if self._get(self._PENDING_POINTER) == pending_id:
                    self._delete(self._PENDING_POINTER)
                return
            raise DeviceSigningKeyStoreError("pending_device_key_not_found")
        self._decode_private(encoded)
        existing = self._get(device_name)
        if existing is not None and existing != encoded:
            raise DeviceSigningKeyStoreError("device_key_already_bound")
        self._set(device_name, encoded)
        if self._get(device_name) != encoded:
            raise DeviceSigningKeyStoreError("device_key_binding_verification_failed")
        receipt_name = self._BOUND_PREFIX + pending_id
        self._set(receipt_name, device_id)
        if self._get(receipt_name) != device_id:
            raise DeviceSigningKeyStoreError("device_key_binding_receipt_failed")
        # Retain pending credential if deletion fails; retry is idempotent.
        if pending_name != device_name:
            self._delete(pending_name)
        if self._get(self._PENDING_POINTER) == pending_id:
            self._delete(self._PENDING_POINTER)

    @_serialized
    def discard_pending_key(self, pending_id: str) -> None:
        """Explicitly discard the current un-enrolled key after enrollment is abandoned."""
        if not isinstance(pending_id, str) or not self._PENDING.fullmatch(pending_id):
            raise ValueError("invalid_pending_key_reference")
        if self._get(self._PENDING_POINTER) != pending_id:
            raise DeviceSigningKeyStoreError("pending_key_reference_mismatch")
        self._delete(self._PREFIX + pending_id)
        self._delete(self._PENDING_POINTER)

    @_serialized
    def delete_device_key(self, device_id: str) -> None:
        """Delete local signing material after the server-side device is revoked."""
        if not isinstance(device_id, str) or not self._DEVICE.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        self._delete(self._PREFIX + device_id)

    def signer_for_device(self, device_id: str) -> Callable[[bytes], bytes]:
        """Return a callback that loads the OS-protected key only when signing."""
        if not isinstance(device_id, str) or not self._DEVICE.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        credential_name = self._PREFIX + device_id

        def sign(message: bytes) -> bytes:
            with self._lock:
                if not isinstance(message, bytes) or len(message) > 8192:
                    raise ValueError("invalid_signing_message")
                encoded = self._get(credential_name)
                if encoded is None:
                    raise DeviceSigningKeyStoreError("device_signing_key_not_found")
                return self._decode_private(encoded).sign(message)

        return sign

    @_serialized
    def public_key_for_device(self, device_id: str) -> bytes:
        """Return only the public key; private material never leaves this store."""
        if not isinstance(device_id, str) or not self._DEVICE.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        encoded = self._get(self._PREFIX + device_id)
        if encoded is None:
            raise DeviceSigningKeyStoreError("device_signing_key_not_found")
        return self._decode_private(encoded).public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )


__all__ = ["DeviceSigningKeyStoreError", "WindowsDeviceSigningKeyStore"]
