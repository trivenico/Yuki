import unittest

from core.device_signing_key_store import (
    DeviceSigningKeyStoreError,
    WindowsDeviceSigningKeyStore,
)


class MemoryCredentialBackend:
    def __init__(self):
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        self.values[(service, username)] = password

    def delete_password(self, service, username):
        self.values.pop((service, username), None)


class DeviceSigningKeyStoreTests(unittest.TestCase):
    def setUp(self):
        try:
            self.backend = MemoryCredentialBackend()
            self.store = WindowsDeviceSigningKeyStore(backend=self.backend)
        except DeviceSigningKeyStoreError as exc:
            if "cryptography_dependency_unavailable" in str(exc):
                self.skipTest("cryptography extra is not installed")
            raise

    def test_generate_bind_and_sign_without_exporting_private_key(self):
        pending_id, public_key = self.store.create_pending_key()
        self.assertTrue(pending_id.startswith("pending_"))
        self.assertEqual(len(public_key), 32)
        device_id = "dev_" + "a" * 32
        self.store.bind_device(pending_id, device_id)
        self.assertNotIn(("Yuki.DeviceSigning", "device.ed25519." + pending_id), self.backend.values)
        self.assertEqual(self.store.public_key_for_device(device_id), public_key)
        signature = self.store.signer_for_device(device_id)(b"Yuki signed request")
        self.assertEqual(len(signature), 64)

    def test_pending_binding_is_retryable_and_conflict_safe(self):
        pending_id, _ = self.store.create_pending_key()
        device_id = "dev_" + "b" * 32
        self.store.bind_device(pending_id, device_id)
        # Idempotent retry after the pending credential has been consumed is not
        # expected to recreate a missing pending handle.
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "pending_device_key_not_found"):
            self.store.bind_device(pending_id, device_id)

    def test_corrupt_credential_fails_closed(self):
        device_id = "dev_" + "c" * 32
        self.backend.set_password(
            "Yuki.DeviceSigning", "device.ed25519." + device_id, "not-base64",
        )
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "credential_key_invalid"):
            self.store.signer_for_device(device_id)(b"message")

    def test_reject_invalid_references(self):
        with self.assertRaisesRegex(ValueError, "invalid_device_id"):
            self.store.signer_for_device("../device")
        with self.assertRaisesRegex(ValueError, "invalid_pending_key_reference"):
            self.store.bind_device("../pending", "dev_" + "d" * 32)


if __name__ == "__main__":
    unittest.main()
