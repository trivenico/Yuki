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

    def test_revoking_device_atomically_cancels_queued_and_running_jobs(self):
        running = self.jobs.claim_next(self.device.token)
        self.assertIsNotNone(running.lease_token)
        queued = self.jobs.create_job(
            "owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="queued",
        )
        self.assertTrue(self.pairing.revoke_device(
            "owner", self.device.device.device_id,
        ))
        stored = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(stored.status, "cancelled")
        self.assertIsNone(stored.lease_token)
        self.assertIsNone(stored.lease_expires_at)
        queued_stored = self.jobs.get_job("owner", queued.job_id)
        self.assertEqual(queued_stored.status, "cancelled")
        self.assertEqual(queued_stored.error_code, "device_revoked")
        with self.assertRaisesRegex(PermissionError, "invalid_device_credential"):
            self.jobs.claim_next(self.device.token)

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

    def test_wrong_lease_token_cannot_complete_job(self):
        claimed = self.jobs.claim_next(self.device.token)
        with self.assertRaisesRegex(ValueError, "not_owned"):
            self.jobs.complete_job(
                self.device.token, self.job.job_id,
                lease_token="z" * 43, result_text="forged",
            )
        self.assertEqual(self.jobs.get_job("owner", self.job.job_id).status, "running")

    def test_expired_worker_lease_retries_are_bounded(self):
        for attempt in range(self.jobs.MAX_ATTEMPTS):
            claimed = self.jobs.claim_next(self.device.token)
            self.assertIsNotNone(claimed)
            with closing(sqlite3.connect(self.database)) as db:
                db.execute("UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                           ("2000-01-01T00:00:00+00:00", self.job.job_id))
                db.commit()
        self.assertIsNone(self.jobs.claim_next(self.device.token))
        stored = self.jobs.get_job("owner", self.job.job_id)
        self.assertEqual(stored.status, "failed")
        self.assertEqual(stored.error_code, "worker_lease_attempts_exhausted")


class _MemoryKeyProvider:
    def __init__(self):
        self.keys = {"test-aes-key-1": b"\x11" * 32}
        self.active = "test-aes-key-1"

    def current_key(self):
        return self.active, self.keys[self.active]

    def get_key(self, key_id):
        return self.keys[key_id]


class InferencePayloadEncryptionTests(unittest.TestCase):
    def setUp(self):
        from core.oauth_aead import AESGCMCredentialCipher
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Path(self.tmp.name) / "encrypted.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge("owner")
        self.device = self.pairing.pair_device(challenge.code, "worker")
        self.provider = _MemoryKeyProvider()
        self.cipher = AESGCMCredentialCipher(self.provider, max_plaintext_bytes=300_000)
        self.jobs = InferenceJobService(self.database, self.pairing, cipher=self.cipher)

    def test_prompt_and_result_are_encrypted_at_rest_and_survive_restart(self):
        job = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="private prompt")
        claimed = self.jobs.claim_next(self.device.token)
        completed = self.jobs.complete_job(self.device.token, job.job_id,
            lease_token=claimed.lease_token, result_text="private result")
        self.assertEqual(completed.input_text, "private prompt")
        self.assertEqual(completed.result_text, "private result")
        self.assertNotIn("private prompt", repr(completed))
        self.assertNotIn("private result", repr(completed))
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("""SELECT input_text,result_text,input_ciphertext,result_ciphertext
                FROM inference_jobs WHERE job_id=?""", (job.job_id,)).fetchone()
        self.assertEqual(row[0], "")
        self.assertIsNone(row[1])
        self.assertNotIn(b"private prompt", bytes(row[2]))
        self.assertNotIn(b"private result", bytes(row[3]))
        restarted = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        stored = restarted.get_job("owner", job.job_id)
        self.assertEqual(stored.input_text, "private prompt")
        self.assertEqual(stored.result_text, "private result")

    def test_ciphertext_is_bound_to_job_and_field(self):
        first = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="first prompt")
        second = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="second prompt")
        with closing(sqlite3.connect(self.database)) as db:
            ciphertext = db.execute("SELECT input_ciphertext FROM inference_jobs WHERE job_id=?",
                                    (first.job_id,)).fetchone()[0]
            db.execute("UPDATE inference_jobs SET input_ciphertext=? WHERE job_id=?",
                        (ciphertext, second.job_id))
            db.commit()
        with self.assertRaisesRegex(ValueError, "decryption_failed"):
            self.jobs.get_job("owner", second.job_id)

    def test_legacy_plaintext_rows_are_migrated_transactionally(self):
        legacy = InferenceJobService(self.database, self.pairing)
        job = legacy.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="legacy prompt")
        migrated = InferenceJobService(self.database, self.pairing, cipher=self.cipher)
        self.assertEqual(migrated.get_job("owner", job.job_id).input_text, "legacy prompt")
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute("SELECT input_text,input_ciphertext FROM inference_jobs WHERE job_id=?",
                             (job.job_id,)).fetchone()
        self.assertEqual(row[0], "")
        self.assertIsNotNone(row[1])

    def test_encrypted_payload_fails_closed_without_key_provider(self):
        job = self.jobs.create_job("owner", model_id="local/model",
            device_id=self.device.device.device_id, input_text="secret")
        plaintext_reader = InferenceJobService(self.database, self.pairing)
        with self.assertRaisesRegex(ValueError, "key_unavailable"):
            plaintext_reader.get_job("owner", job.job_id)


if __name__ == "__main__":
    unittest.main()
