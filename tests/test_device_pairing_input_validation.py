import tempfile
import unittest
from pathlib import Path

from core.device_pairing import DevicePairingError, DevicePairingService


class DevicePairingInputValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = DevicePairingService(Path(self.temp.name) / "pairing.sqlite")
        self.challenge = self.service.create_pairing_challenge("owner")
        self.credential = self.service.pair_device(self.challenge.code, "worker")

    def test_non_ascii_and_malformed_pairing_codes_are_rejected(self):
        for code in ("é" * 32, "x" * 19, "x" * 129, "a" * 20 + " "):
            with self.subTest(code=code[:8]):
                with self.assertRaises(DevicePairingError):
                    self.service.pair_device(code, "another-worker")

    def test_non_ascii_and_malformed_device_tokens_are_rejected(self):
        for token in ("é" * 43, "x" * 19, "x" * 129, "a" * 42 + "!"):
            with self.subTest(token=token[:8]):
                self.assertIsNone(self.service.authenticate_device(token))

    def test_issued_credentials_still_authenticate(self):
        authenticated = self.service.authenticate_device(self.credential.token)
        self.assertIsNotNone(authenticated)
        self.assertEqual(authenticated.device_id, self.credential.device.device_id)
        self.assertEqual(authenticated.owner_id, self.credential.device.owner_id)
        self.assertEqual(authenticated.name, self.credential.device.name)


if __name__ == "__main__":
    unittest.main()
