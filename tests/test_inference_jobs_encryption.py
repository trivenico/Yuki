import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from core.inference_payload_cipher import ChunkedInferencePayloadCipher
from core.oauth_aead import AESGCMCredentialCipher, OAuthKeyUnavailable


class KeyProvider:
    def __init__(self):
        self.keys = {"key-v1": b"k" * 32}
        self.active = "key-v1"

    def current_key(self):
        return self.active, self.keys[self.active]

    def get_key(self, key_id):
        return self.keys[key_id]


class InferenceJobEncryptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "yuki.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge("owner")
        self.device = self.pairing.pair_device(challenge.code, "worker")
        self.cipher = ChunkedInferencePayloadCipher(AESGCMCredentialCipher(KeyProvider()))

    def test_new_jobs_store_prompt_and_result_only_as_ciphertext(self):
        jobs = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        prompt = "private prompt " * 2500
        result = "private result " * 2500
        job = jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text=prompt,
        )
        claimed = jobs.claim_next(self.device.token)
        completed = jobs.complete_job(
            self.device.token, claimed.job_id,
            lease_token=claimed.lease_token, result_text=result,
        )

        with sqlite3.connect(self.database) as db:
            raw = db.execute(
                "SELECT input_text,result_text,input_ciphertext,result_ciphertext "
                "FROM inference_jobs WHERE job_id=?", (job.job_id,)
            ).fetchone()
        self.assertEqual(raw[0], "")
        self.assertIsNone(raw[1])
        self.assertIsNotNone(raw[2])
        self.assertIsNotNone(raw[3])
        self.assertNotIn(prompt.encode(), bytes(raw[2]))
        self.assertNotIn(result.encode(), bytes(raw[3]))
        self.assertEqual(completed.input_text, prompt)
        self.assertEqual(completed.result_text, result)

    def test_legacy_plaintext_rows_are_migrated_transactionally_and_idempotently(self):
        legacy = InferenceJobService(self.database, self.pairing)
        prompt = "legacy private prompt"
        job = legacy.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text=prompt,
        )
        claimed = legacy.claim_next(self.device.token)
        legacy.complete_job(
            self.device.token, claimed.job_id,
            lease_token=claimed.lease_token, result_text="legacy private result",
        )

        encrypted = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        restored = encrypted.get_job("owner", job.job_id)
        self.assertEqual(restored.input_text, prompt)
        self.assertEqual(restored.result_text, "legacy private result")
        # Reopening must not re-encrypt, corrupt, or lose either payload.
        reopened = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        self.assertEqual(reopened.get_job("owner", job.job_id).result_text, "legacy private result")
        with sqlite3.connect(self.database) as db:
            row = db.execute(
                "SELECT input_text,result_text,input_ciphertext,result_ciphertext "
                "FROM inference_jobs WHERE job_id=?", (job.job_id,)
            ).fetchone()
        self.assertEqual(row[0], "")
        self.assertIsNone(row[1])
        self.assertIsNotNone(row[2])
        self.assertIsNotNone(row[3])

    def test_encrypted_rows_cannot_be_read_without_the_cipher(self):
        jobs = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        job = jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="private",
        )
        plaintext_service = InferenceJobService(self.database, self.pairing)
        with self.assertRaisesRegex(RuntimeError, "inference_payload_cipher_required"):
            plaintext_service.get_job("owner", job.job_id)

    def test_ciphertext_tampering_fails_closed(self):
        jobs = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        job = jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="private prompt",
        )
        with sqlite3.connect(self.database) as db:
            encrypted = db.execute(
                "SELECT input_ciphertext FROM inference_jobs WHERE job_id=?", (job.job_id,)
            ).fetchone()[0]
            changed = bytearray(encrypted)
            changed[-1] ^= 1
            db.execute(
                "UPDATE inference_jobs SET input_ciphertext=? WHERE job_id=?",
                (bytes(changed), job.job_id),
            )
            db.commit()
        with self.assertRaises(OAuthKeyUnavailable):
            jobs.get_job("owner", job.job_id)


if __name__ == "__main__":
    unittest.main()
