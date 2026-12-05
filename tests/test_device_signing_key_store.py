import unittest
from concurrent.futures import ThreadPoolExecutor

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
        recovered_id, recovered_public = self.store.recover_pending_key()
        self.assertEqual(recovered_id, pending_id)
        self.assertEqual(len(recovered_public), 32)
        self.store.bind_device(pending_id, device_id)
        self.store.bind_device(pending_id, device_id)
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "pending_device_key_not_found"):
            self.store.bind_device(pending_id, "dev_" + "c" * 32)
        self.assertIsNone(self.store.recover_pending_key())

    def test_pending_key_can_be_recovered_after_store_reconstruction(self):
        pending_id, public_key = self.store.create_pending_key()
        restarted = WindowsDeviceSigningKeyStore(backend=self.backend)
        self.assertEqual(restarted.recover_pending_key(), (pending_id, public_key))

    def test_binding_retry_after_pending_delete_failure(self):
        pending_id, public_key = self.store.create_pending_key()
        device_id = "dev_" + "f" * 32
        original_delete = self.backend.delete_password
        failed = {"once": False}
        def fail_pending_once(service, username):
            if username == "device.ed25519." + pending_id and not failed["once"]:
                failed["once"] = True
                raise OSError("simulated interruption")
            original_delete(service, username)
        self.backend.delete_password = fail_pending_once
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "credential_delete_failed"):
            self.store.bind_device(pending_id, device_id)
        self.assertEqual(self.store.recover_pending_key(), (pending_id, public_key))
        self.store.bind_device(pending_id, device_id)
        self.assertIsNone(self.store.recover_pending_key())

    def test_second_pending_enrollment_is_rejected_until_resolution(self):
        self.store.create_pending_key()
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "pending_enrollment_already_in_progress"):
            self.store.create_pending_key()

    def test_explicit_pending_and_revoked_device_key_cleanup(self):
        pending_id, _ = self.store.create_pending_key()
        self.store.discard_pending_key(pending_id)
        self.assertIsNone(self.store.recover_pending_key())
        device_id = "dev_" + "9" * 32
        pending_id, _ = self.store.create_pending_key()
        self.store.bind_device(pending_id, device_id)
        self.store.delete_device_key(device_id)
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "device_signing_key_not_found"):
            self.store.signer_for_device(device_id)(b"message")

    def test_existing_device_key_conflict_is_rejected(self):
        first_id, _ = self.store.create_pending_key()
        self.store.bind_device(first_id, "dev_" + "1" * 32)
        second_id, _ = self.store.create_pending_key()
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "device_key_already_bound"):
            self.store.bind_device(second_id, "dev_" + "1" * 32)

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


    def test_concurrent_pending_creation_keeps_one_recoverable_key(self):
        def create():
            try:
                return self.store.create_pending_key()
            except DeviceSigningKeyStoreError as exc:
                if "pending_enrollment_already_in_progress" in str(exc):
                    return None
                raise

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: create(), range(8)))

        created = [result for result in results if result is not None]
        self.assertEqual(len(created), 1)
        pending_id, public_key = created[0]
        self.assertEqual(self.store.recover_pending_key(), (pending_id, public_key))
        key_credentials = [
            name for (service, name) in self.backend.values
            if service == "Yuki.DeviceSigning" and name.startswith("device.ed25519.pending_") and name != "device.ed25519.pending.current"
        ]
        self.assertEqual(key_credentials, ["device.ed25519." + pending_id])

    def test_signer_callback_fails_after_local_key_deletion(self):
        pending_id, _ = self.store.create_pending_key()
        device_id = "dev_" + "e" * 32
        self.store.bind_device(pending_id, device_id)
        signer = self.store.signer_for_device(device_id)
        self.store.delete_device_key(device_id)
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "device_signing_key_not_found"):
            signer(b"must not sign after deletion")

    def test_binding_receipt_mismatch_never_adopts_another_device_key(self):
        pending_id, _ = self.store.create_pending_key()
        device_id = "dev_" + "2" * 32
        self.store.bind_device(pending_id, device_id)
        self.backend.delete_password("Yuki.DeviceSigning", "device.ed25519." + pending_id)
        self.backend.set_password(
            "Yuki.DeviceSigning", "device.ed25519.bound." + pending_id,
            "dev_" + "3" * 32,
        )
        with self.assertRaisesRegex(DeviceSigningKeyStoreError, "pending_device_key_not_found"):
            self.store.bind_device(pending_id, device_id)



if __name__ == "__main__":
    unittest.main()
