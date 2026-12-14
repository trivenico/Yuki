import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService


class InferenceJobLeaseFencingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "yuki.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge("owner")
        self.device = self.pairing.pair_device(challenge.code, "worker")
        self.jobs = InferenceJobService(self.database, self.pairing)
        self.job = self.jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="hello",
        )

    def _expire(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", self.job.job_id),
            )
            db.commit()

    def test_reclaim_rotates_secret_and_fences_stale_completion(self):
        first = self.jobs.claim_next(self.device.token)
        self.assertIsNotNone(first.lease_token)
        self.assertNotIn("lease_token", first.public_dict())
        self.assertNotIn(first.lease_token, repr(first))
        self.assertIsNone(self.jobs.get_job("owner", self.job.job_id).lease_token)

        with closing(sqlite3.connect(self.database)) as db:
            stored = db.execute(
                "SELECT lease_token_hash FROM inference_jobs WHERE job_id=?",
                (self.job.job_id,),
            ).fetchone()[0]
        self.assertNotEqual(stored, first.lease_token)
        self._expire()

        second = self.jobs.claim_next(self.device.token)
        self.assertNotEqual(first.lease_token, second.lease_token)
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token=first.lease_token, result_text="stale",
            )
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "running")

        completed = self.jobs.complete_job(
            self.device.token, self.job.job_id,
            lease_token=second.lease_token, result_text="current",
        )
        self.assertEqual(completed.status, "succeeded")
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).result_text, "current")

    def test_cancel_revokes_inflight_lease_token(self):
        claimed = self.jobs.claim_next(self.device.token)
        self.assertTrue(self.jobs.cancel_job("owner", self.job.job_id))
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token=claimed.lease_token, result_text="late",
            )
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "cancelled")

    def test_revoking_device_cancels_queued_and_running_jobs(self):
        claimed = self.jobs.claim_next(self.device.token)
        self.assertIsNotNone(claimed)
        self.assertTrue(self.pairing.revoke_device("owner", self.device.device.device_id))
        job = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(job.status, "cancelled")
        self.assertIsNone(job.lease_expires_at)
        with self.assertRaises(PermissionError):
            self.jobs.claim_next(self.device.token)

    def test_wrong_lease_token_cannot_complete_job(self):
        claimed = self.jobs.claim_next(self.device.token)
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token="z" * 43, result_text="forged",
            )
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "running")

class _TestAEAD:
    def __init__(self):
        import hashlib
        self.key = b"test-only-inference-key"
        self._hashlib = hashlib

    def encrypt(self, plaintext, *, associated_data):
        import hmac
        stream = (self.key * ((len(plaintext) // len(self.key)) + 1))[:len(plaintext)]
        encrypted = bytes(a ^ b for a, b in zip(plaintext, stream))
        tag = hmac.new(self.key, associated_data + encrypted, self._hashlib.sha256).digest()
        return "test-key-v1", tag + encrypted

    def decrypt(self, key_id, ciphertext, *, associated_data):
        import hmac
        if key_id != "test-key-v1" or len(ciphertext) < 32:
            raise ValueError("invalid")
        tag, encrypted = ciphertext[:32], ciphertext[32:]
        expected = hmac.new(self.key, associated_data + encrypted, self._hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError("authentication failed")
        stream = (self.key * ((len(encrypted) // len(self.key)) + 1))[:len(encrypted)]
        return bytes(a ^ b for a, b in zip(encrypted, stream))


class InferencePayloadEncryptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "inference.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge("owner")
        self.device = self.pairing.pair_device(challenge.code, "worker")
        self.cipher = _TestAEAD()
        self.jobs = InferenceJobService(self.database, self.pairing, cipher=self.cipher)

    def test_prompt_and_result_are_encrypted_at_rest_and_round_trip(self):
        import sqlite3
        job = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="private prompt")
        claimed = self.jobs.claim_next(self.device.token)
        self.jobs.complete_job(self.device.token, job.job_id,
            lease_token=claimed.lease_token, result_text="private result")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT input_text,result_text,input_ciphertext,result_ciphertext FROM inference_jobs WHERE job_id=?",
                (job.job_id,)).fetchone()
        self.assertEqual(row[0], "")
        self.assertIsNone(row[1])
        self.assertNotIn(b"private prompt", bytes(row[2]))
        self.assertNotIn(b"private result", bytes(row[3]))
        restarted = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        stored = restarted.get_job("owner", job.job_id)
        self.assertEqual(stored.input_text, "private prompt")
        self.assertEqual(stored.result_text, "private result")

    def test_ciphertext_is_bound_to_job_owner_and_field(self):
        import sqlite3
        first = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="first private prompt")
        second = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="second private prompt")
        with closing(sqlite3.connect(self.database)) as db:
            one = db.execute("SELECT input_ciphertext FROM inference_jobs WHERE job_id=?", (first.job_id,)).fetchone()[0]
            db.execute("UPDATE inference_jobs SET input_ciphertext=? WHERE job_id=?", (one, second.job_id))
            db.commit()
        with self.assertRaisesRegex(ValueError, "decryption_failed"):
            self.jobs.get_job("owner", second.job_id)

    def test_legacy_plaintext_rows_are_migrated_before_becoming_available(self):
        import sqlite3
        job = InferenceJobService(self.database, self.pairing).create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="legacy prompt",
        )
        migrated = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        self.assertEqual(migrated.get_job("owner", job.job_id).input_text, "legacy prompt")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT input_text,input_ciphertext FROM inference_jobs WHERE job_id=?", (job.job_id,)).fetchone()
        self.assertEqual(row[0], "")
        self.assertIsNotNone(row[1])



if __name__ == "__main__":
    unittest.main()
