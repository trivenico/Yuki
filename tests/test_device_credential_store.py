import unittest
from unittest.mock import patch

from core.device_credential_store import (
    DeviceCredentialError,
    DeviceCredentialNotFound,
    DeviceCredentialStore,
)


class _SecretServiceBackend:
    __module__ = "keyring.backends.SecretService"
    priority = 1

    def __init__(self):
        self.values = {}
        self.fail = None

    def get_password(self, service, username):
        if self.fail == "read":
            raise RuntimeError("sensitive backend detail")
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        if self.fail == "write":
            raise RuntimeError("sensitive backend detail")
        self.values[(service, username)] = password

    def delete_password(self, service, username):
        if self.fail == "delete":
            raise RuntimeError("sensitive backend detail")
        del self.values[(service, username)]


class _FileBackend(_SecretServiceBackend):
    __module__ = "keyrings.alt.file"


class DeviceCredentialStoreTests(unittest.TestCase):
    def setUp(self):
        self.backend = _SecretServiceBackend()
        self.store = DeviceCredentialStore("local-owner-123456789012345678901234", backend=self.backend)

    def test_store_and_read_token_without_persisting_owner_identifier(self):
        token = "Abcdefghijklmnopqrstuvwxyz_0123456789-"
        self.store.store_token("device-123", token)
        self.assertEqual(self.store.get_token("device-123"), token)
        self.assertEqual(len(self.backend.values), 1)
        account = next(iter(self.backend.values))[1]
        self.assertNotIn("local-owner", account)
        self.assertNotIn("device-123", account)

    def test_owner_and_device_scopes_are_isolated(self):
        first = DeviceCredentialStore("owner-one", backend=self.backend)
        second = DeviceCredentialStore("owner-two", backend=self.backend)
        first.store_token("device-123", "x" * 32)
        second.store_token("device-123", "y" * 32)
        self.assertEqual(first.get_token("device-123"), "x" * 32)
        self.assertEqual(second.get_token("device-123"), "y" * 32)
        with self.assertRaises(DeviceCredentialNotFound):
            first.get_token("device-456")

    def test_duplicate_store_requires_explicit_replace(self):
        self.store.store_token("device-123", "x" * 32)
        with self.assertRaisesRegex(DeviceCredentialError, "already_exists"):
            self.store.store_token("device-123", "y" * 32)
        self.store.store_token("device-123", "y" * 32, replace=True)
        self.assertEqual(self.store.get_token("device-123"), "y" * 32)

    def test_delete_requires_literal_confirmation_and_verifies_absence(self):
        self.store.store_token("device-123", "x" * 32)
        with self.assertRaisesRegex(DeviceCredentialError, "confirmation"):
            self.store.delete_token("device-123", confirmed=1)
        self.assertTrue(self.store.delete_token("device-123", confirmed=True))
        self.assertFalse(self.store.delete_token("device-123", confirmed=True))
        with self.assertRaises(DeviceCredentialNotFound):
            self.store.get_token("device-123")

    def test_rejects_file_backend_and_invalid_token_or_identifier(self):
        with self.assertRaisesRegex(DeviceCredentialError, "unsupported_credential_backend"):
            DeviceCredentialStore("owner", backend=_FileBackend())
        for token in ("short", "x" * 257, "x" * 31 + "/", "x" * 31 + "\n"):
            with self.subTest(token=repr(token)):
                with self.assertRaises(ValueError):
                    self.store.store_token("device-123", token)
        with self.assertRaises(ValueError):
            self.store.get_token("../other-device")

    def test_backend_error_messages_are_sanitized(self):
        self.backend.fail = "read"
        with self.assertRaisesRegex(DeviceCredentialError, "read_failed") as raised:
            self.store.get_token("device-123")
        self.assertNotIn("sensitive backend detail", str(raised.exception))

    def test_backend_must_match_current_platform(self):
        class _WindowsBackend:
            __module__ = "keyring.backends.Windows"
            priority = 1
        with patch("core.device_credential_store.sys.platform", "linux"):
            with self.assertRaisesRegex(DeviceCredentialError, "unsupported_credential_backend"):
                DeviceCredentialStore("owner", backend=_WindowsBackend())


if __name__ == "__main__":
    unittest.main()
