"""Tests for owner-scoped OS-keyring storage of paired-device credentials."""
import unittest

from ui.desktop.remote_credentials import (
    RemoteDeviceCredentialError,
    RemoteDeviceCredentialStore,
)


class MemoryKeyring:
    def __init__(self):
        self.values = {}
        self.fail_reads = False
        self.fail_writes = False

    def get_password(self, service, account):
        if self.fail_reads:
            raise RuntimeError("backend secret")
        return self.values.get((service, account))

    def set_password(self, service, account, password):
        if self.fail_writes:
            raise RuntimeError("backend secret")
        self.values[(service, account)] = password

    def delete_password(self, service, account):
        del self.values[(service, account)]


class RemoteDeviceCredentialStoreTests(unittest.TestCase):
    def setUp(self):
        self.backend = MemoryKeyring()
        self.store = RemoteDeviceCredentialStore("owner-a", self.backend)

    def test_round_trip_and_delete(self):
        token = "d" * 43
        self.store.store("dev_123", token)
        self.assertEqual(self.store.get("dev_123"), token)
        self.assertTrue(self.store.delete("dev_123"))
        self.assertIsNone(self.store.get("dev_123"))
        self.assertFalse(self.store.delete("dev_123"))

    def test_credentials_are_scoped_by_owner_and_device(self):
        token = "d" * 43
        self.store.store("dev_123", token)
        other_owner = RemoteDeviceCredentialStore("owner-b", self.backend)
        other_device = RemoteDeviceCredentialStore("owner-a", self.backend)
        self.assertIsNone(other_owner.get("dev_123"))
        self.assertIsNone(other_device.get("dev_456"))

    def test_owner_session_store_round_trip_and_delete(self):
        from ui.desktop.remote_credentials import RemoteYukiSessionStore

        sessions = RemoteYukiSessionStore("owner-a", self.backend)
        token = "s" * 43
        sessions.store(token)
        self.assertEqual(sessions.get(), token)
        self.assertTrue(sessions.delete())
        self.assertIsNone(sessions.get())
        self.assertFalse(sessions.delete())

    def test_owner_session_isolated_by_identity(self):
        from ui.desktop.remote_credentials import RemoteYukiSessionStore

        RemoteYukiSessionStore("owner-a", self.backend).store("s" * 43)
        self.assertIsNone(RemoteYukiSessionStore("owner-b", self.backend).get())

    def test_owner_identity_is_hashed_in_keyring_account(self):
        self.store.store("dev_123", "d" * 43)
        account = next(iter(self.backend.values))[1]
        self.assertNotIn("owner-a", account)
        self.assertTrue(account.endswith(":dev_123"))

    def test_invalid_device_ids_and_tokens_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.store("../device", "d" * 43)
        with self.assertRaises(ValueError):
            self.store.store("dev_123", "short")
        self.assertEqual(self.backend.values, {})

    def test_backend_errors_are_sanitized(self):
        self.backend.fail_writes = True
        with self.assertRaisesRegex(RemoteDeviceCredentialError, "store_failed") as raised:
            self.store.store("dev_123", "d" * 43)
        self.assertNotIn("backend secret", str(raised.exception))

    def test_read_errors_fail_closed(self):
        self.backend.fail_reads = True
        with self.assertRaisesRegex(RemoteDeviceCredentialError, "read_failed") as raised:
            self.store.get("dev_123")
        self.assertNotIn("backend secret", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
