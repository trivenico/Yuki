"""Owner-scoped paired-device credential custody using native OS vaults."""
from __future__ import annotations

import hashlib
import re
import sys
from typing import Protocol

_SERVICE = "Yuki.DeviceAgent.v1"
_DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_DEVICE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{20,256}$")


class DeviceCredentialError(RuntimeError):
    """Stable, non-sensitive device credential failure."""


class DeviceCredentialNotFound(DeviceCredentialError):
    """No stored credential exists for the requested paired device."""


class PasswordBackend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


def _native_backend():
    """Instantiate the concrete native backend; never use automatic selection."""
    try:
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring
            backend = WinVaultKeyring()
            expected = "keyring.backends.Windows"
        elif sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
            backend = Keyring()
            expected = "keyring.backends.macOS"
        elif sys.platform.startswith("linux"):
            from keyring.backends.SecretService import Keyring
            backend = Keyring()
            expected = "keyring.backends.SecretService"
        else:
            raise DeviceCredentialError("unsupported_native_credential_store")
        if not type(backend).__module__.startswith(expected):
            raise DeviceCredentialError("unexpected_native_credential_backend")
        priority = getattr(backend, "priority", 0)
        if not isinstance(priority, (int, float)) or isinstance(priority, bool) or priority <= 0:
            raise DeviceCredentialError("native_credential_store_unavailable")
        return backend
    except DeviceCredentialError:
        raise
    except Exception:
        raise DeviceCredentialError("native_credential_store_unavailable") from None


class DeviceCredentialStore:
    """Store a device bearer token under a hashed local-owner/device key.

    The local owner ID is a namespace only, not proof of authentication. The
    OS account and its native credential manager remain the local trust boundary.
    """

    def __init__(self, owner_id: str, *, backend: PasswordBackend | None = None):
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError("invalid_owner_scope")
        self._owner_digest = hashlib.sha256(owner_id.strip().encode("utf-8")).hexdigest()
        self._backend = backend if backend is not None else _native_backend()
        self._validate_backend(self._backend)

    @staticmethod
    def _validate_backend(backend: PasswordBackend) -> None:
        module = type(backend).__module__
        if sys.platform == "win32":
            expected = "keyring.backends.Windows"
        elif sys.platform == "darwin":
            expected = "keyring.backends.macOS"
        elif sys.platform.startswith("linux"):
            expected = "keyring.backends.SecretService"
        else:
            raise DeviceCredentialError("unsupported_native_credential_store")
        priority = getattr(backend, "priority", 0)
        if (
            not module.startswith(expected)
            or not isinstance(priority, (int, float))
            or isinstance(priority, bool)
            or priority <= 0
        ):
            raise DeviceCredentialError("unsupported_credential_backend")

    @staticmethod
    def _device_id(device_id: str) -> str:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        return device_id

    def _account(self, device_id: str) -> str:
        material = (self._owner_digest + "\0" + self._device_id(device_id)).encode("ascii")
        return hashlib.sha256(material).hexdigest()

    @staticmethod
    def _token(token: str) -> str:
        if not isinstance(token, str) or not _DEVICE_TOKEN.fullmatch(token):
            raise ValueError("invalid_device_token")
        return token

    def store_token(self, device_id: str, token: str, *, replace: bool = False) -> None:
        account = self._account(device_id)
        secret = self._token(token)
        if type(replace) is not bool:
            raise ValueError("invalid_replace_flag")
        try:
            existing = self._backend.get_password(_SERVICE, account)
            if existing is not None and not replace:
                raise DeviceCredentialError("device_credential_already_exists")
            self._backend.set_password(_SERVICE, account, secret)
            if self._backend.get_password(_SERVICE, account) != secret:
                raise DeviceCredentialError("device_credential_persistence_unverified")
        except DeviceCredentialError:
            raise
        except Exception:
            raise DeviceCredentialError("native_credential_store_write_failed") from None

    def get_token(self, device_id: str) -> str:
        account = self._account(device_id)
        try:
            token = self._backend.get_password(_SERVICE, account)
        except Exception:
            raise DeviceCredentialError("native_credential_store_read_failed") from None
        if token is None:
            raise DeviceCredentialNotFound("device_credential_not_found")
        return self._token(token)

    def delete_token(self, device_id: str, *, confirmed: bool) -> bool:
        if confirmed is not True:
            raise DeviceCredentialError("explicit_confirmation_required")
        account = self._account(device_id)
        try:
            existing = self._backend.get_password(_SERVICE, account)
            if existing is None:
                return False
            self._backend.delete_password(_SERVICE, account)
            if self._backend.get_password(_SERVICE, account) is not None:
                raise DeviceCredentialError("device_credential_deletion_unverified")
            return True
        except DeviceCredentialError:
            raise
        except Exception:
            raise DeviceCredentialError("native_credential_store_delete_failed") from None
