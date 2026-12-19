"""Owner-scoped paired-device credentials in the operating-system keyring.

The store never writes device bearer tokens to Yuki's SQLite databases, config
files, logs, or application preferences. A recognized OS credential backend is
required; callers may inject a backend for deterministic tests.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from ui.desktop.auth import load_os_keyring

_DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class RemoteDeviceCredentialError(RuntimeError):
    """A sanitized credential-store failure."""


class RemoteDeviceCredentialStore:
    """Persist paired-device tokens using Windows Credential Locker, Keychain or Secret Service."""

    def __init__(
        self,
        owner_id: str,
        keyring_backend: Any,
        *,
        service_name: str = "yuki.desktop.remote-device",
    ) -> None:
        if (
            not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 128
            or not owner_id.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("invalid_owner_id")
        for method in ("get_password", "set_password", "delete_password"):
            if not callable(getattr(keyring_backend, method, None)):
                raise TypeError("keyring_backend_missing_" + method)
        if not isinstance(service_name, str) or not service_name.strip() or len(service_name) > 128:
            raise ValueError("invalid_service_name")
        self._owner_key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        self._service = service_name
        self._keyring = keyring_backend

    @classmethod
    def from_os_keyring(cls, owner_id: str) -> "RemoteDeviceCredentialStore":
        """Construct using the same fail-closed OS backend policy as desktop login."""
        return cls(owner_id, load_os_keyring())

    def store(self, device_id: str, token: str) -> None:
        account = self._account(device_id)
        if (
            not isinstance(token, str) or not 20 <= len(token) <= 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in token)
        ):
            raise ValueError("invalid_device_credential")
        try:
            self._keyring.set_password(self._service, account, token)
            verified = self._keyring.get_password(self._service, account)
            if not isinstance(verified, str) or verified != token:
                raise RuntimeError("credential_verification_failed")
        except Exception as exc:
            raise RemoteDeviceCredentialError("device_credential_store_failed") from exc

    def save(self, device_id: str, token: str) -> None:
        """Compatibility name used by the desktop controller for a verified vault write."""
        self.store(device_id, token)

    def get(self, device_id: str) -> str | None:
        account = self._account(device_id)
        try:
            token = self._keyring.get_password(self._service, account)
        except Exception as exc:
            raise RemoteDeviceCredentialError("device_credential_read_failed") from exc
        if token is None:
            return None
        if (
            not isinstance(token, str) or not 20 <= len(token) <= 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in token)
        ):
            raise RemoteDeviceCredentialError("device_credential_integrity_failure")
        return token

    def delete(self, device_id: str) -> bool:
        account = self._account(device_id)
        try:
            if self._keyring.get_password(self._service, account) is None:
                return False
            self._keyring.delete_password(self._service, account)
            return True
        except Exception as exc:
            raise RemoteDeviceCredentialError("device_credential_delete_failed") from exc

    def _account(self, device_id: str) -> str:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        return self._owner_key + ":" + device_id


class RemoteYukiSessionStore:
    """Owner-scoped OS-keyring storage for the cloud API's independent login session."""

    def __init__(
        self,
        owner_id: str,
        keyring_backend: Any,
        *,
        service_name: str = "yuki.desktop.remote-session",
    ) -> None:
        if (
            not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 128
            or not owner_id.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("invalid_owner_id")
        for method in ("get_password", "set_password", "delete_password"):
            if not callable(getattr(keyring_backend, method, None)):
                raise TypeError("keyring_backend_missing_" + method)
        if not isinstance(service_name, str) or not service_name.strip() or len(service_name) > 128:
            raise ValueError("invalid_service_name")
        self._account = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        self._service = service_name
        self._keyring = keyring_backend

    @classmethod
    def from_os_keyring(cls, owner_id: str) -> "RemoteYukiSessionStore":
        return cls(owner_id, load_os_keyring())

    def store(self, token: str) -> None:
        if (
            not isinstance(token, str) or not 20 <= len(token) <= 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in token)
        ):
            raise ValueError("invalid_owner_session_token")
        try:
            self._keyring.set_password(self._service, self._account, token)
            if self._keyring.get_password(self._service, self._account) != token:
                raise RuntimeError("credential_verification_failed")
        except Exception as exc:
            raise RemoteDeviceCredentialError("owner_session_store_failed") from exc

    def get(self) -> str | None:
        try:
            token = self._keyring.get_password(self._service, self._account)
        except Exception as exc:
            raise RemoteDeviceCredentialError("owner_session_read_failed") from exc
        if token is None:
            return None
        if (
            not isinstance(token, str) or not 20 <= len(token) <= 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in token)
        ):
            raise RemoteDeviceCredentialError("owner_session_integrity_failure")
        return token

    def delete(self) -> bool:
        try:
            if self._keyring.get_password(self._service, self._account) is None:
                return False
            self._keyring.delete_password(self._service, self._account)
            return True
        except Exception as exc:
            raise RemoteDeviceCredentialError("owner_session_delete_failed") from exc

