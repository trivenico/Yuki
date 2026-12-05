import tempfile
import unittest
from pathlib import Path

from core.device_pairing import DevicePairingService
from core.inference_runtime import build_inference_job_service
from core.oauth_os_key_provider import OAuthOSKeyStoreError


class ReadyKeyProvider:
    def __init__(self):
        self.key = b"i" * 32

    def current_key(self):
        return "aesgcm-test-key", self.key

    def get_key(self, key_id):
        if key_id != "aesgcm-test-key":
            raise OAuthOSKeyStoreError("historical_key_unavailable")
        return self.key


class UninitializedKeyProvider:
    def current_key(self):
        raise OAuthOSKeyStoreError("os_key_provider_not_initialized")

    def get_key(self, key_id):
        raise OAuthOSKeyStoreError("os_key_provider_not_initialized")


class InferenceRuntimeFactoryTests(unittest.TestCase):
    def test_factory_builds_encrypted_job_service(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "inference.sqlite"
            pairing = DevicePairingService(database)
            service = build_inference_job_service(
                database, pairing, key_provider=ReadyKeyProvider(),
            )
            self.assertTrue(service.encryption_enabled)

    def test_factory_fails_startup_when_key_store_is_not_initialized(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "inference.sqlite"
            pairing = DevicePairingService(database)
            with self.assertRaisesRegex(OAuthOSKeyStoreError, "not_initialized"):
                build_inference_job_service(
                    database, pairing, key_provider=UninitializedKeyProvider(),
                )


if __name__ == "__main__":
    unittest.main()
