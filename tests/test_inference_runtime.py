import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from core.device_pairing import DevicePairingService
from core.inference_runtime import build_inference_job_service
from yuki_cli import run_cli


class MemoryKeyProvider:
    def __init__(self):
        self.key = b"m" * 32

    def current_key(self):
        return "test-key-v1", self.key

    def get_key(self, key_id):
        if key_id != "test-key-v1":
            raise KeyError(key_id)
        return self.key


class MissingKeyProvider:
    def current_key(self):
        raise RuntimeError("keyring_unavailable")

    def get_key(self, key_id):
        raise RuntimeError("keyring_unavailable")


class InferenceRuntimeFactoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "yuki.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge("owner")
        self.device = self.pairing.pair_device(challenge.code, "worker")

    def test_factory_always_uses_encrypted_payload_storage(self):
        jobs = build_inference_job_service(
            str(self.database), self.pairing, key_provider=MemoryKeyProvider()
        )
        job = jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="private runtime prompt",
        )
        with sqlite3.connect(self.database) as db:
            row = db.execute(
                "SELECT input_text,input_ciphertext FROM inference_jobs WHERE job_id=?",
                (job.job_id,),
            ).fetchone()
        self.assertEqual(row[0], "")
        self.assertIsNotNone(row[1])
        self.assertEqual(job.input_text, "private runtime prompt")


    def test_cli_key_initialization_is_explicit_and_reports_only_metadata(self):
        output = []
        with patch("core.oauth_os_key_provider.OSKeyringOAuthKeyProvider") as provider_type:
            provider = provider_type.return_value
            provider.current_key.return_value = ("key-id-only", b"secret-key-material")
            provider.key_ids.return_value = ("key-id-only",)
            result = run_cli(
                ["security", "inference-keys", "initialize"],
                output_fn=output.append,
            )
        self.assertEqual(result, 0)
        provider.initialize.assert_called_once_with()
        self.assertNotIn("secret-key-material", "".join(output))
        self.assertIn("key-id-only", "".join(output))

    def test_cli_key_status_does_not_initialize_missing_key_material(self):
        output = []
        with patch("core.oauth_os_key_provider.OSKeyringOAuthKeyProvider") as provider_type:
            provider = provider_type.return_value
            provider.current_key.return_value = ("key-id-only", b"secret-key-material")
            provider.key_ids.return_value = ("key-id-only",)
            result = run_cli(
                ["security", "inference-keys", "status"],
                output_fn=output.append,
            )
        self.assertEqual(result, 0)
        provider.initialize.assert_not_called()
        self.assertNotIn("secret-key-material", "".join(output))

    def test_factory_fails_closed_when_key_custody_is_unavailable(self):
        with self.assertRaisesRegex(RuntimeError, "keyring_unavailable"):
            build_inference_job_service(
                str(self.database), self.pairing, key_provider=MissingKeyProvider()
            )


if __name__ == "__main__":
    unittest.main()
