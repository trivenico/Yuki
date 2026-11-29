import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService


class InferenceLeaseRetryLimitTests(unittest.TestCase):
    def test_expired_leases_are_retried_only_up_to_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "inference.sqlite"
            pairing = DevicePairingService(database)
            challenge = pairing.create_pairing_challenge("owner")
            device = pairing.pair_device(challenge.code, "worker")
            jobs = InferenceJobService(database, pairing, lease_seconds=15)
            job = jobs.create_job(
                "owner", model_id="local/model",
                device_id=device.device.device_id, input_text="bounded work",
            )

            for attempt in range(1, jobs.MAX_ATTEMPTS + 1):
                claimed = jobs.claim_next(device.token)
                self.assertIsNotNone(claimed)
                with sqlite3.connect(database) as db:
                    count = db.execute(
                        "SELECT attempt_count FROM inference_jobs WHERE job_id=?",
                        (job.job_id,),
                    ).fetchone()[0]
                    self.assertEqual(count, attempt)
                    db.execute(
                        "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                        ("2000-01-01T00:00:00+00:00", job.job_id),
                    )

            self.assertIsNone(jobs.claim_next(device.token))
            final = jobs.get_job("owner", job.job_id)
            self.assertEqual(final.status, "failed")
            self.assertEqual(final.error_code, "worker_lease_attempts_exhausted")
            with sqlite3.connect(database) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT attempt_count FROM inference_jobs WHERE job_id=?",
                        (job.job_id,),
                    ).fetchone()[0],
                    jobs.MAX_ATTEMPTS,
                )


if __name__ == "__main__":
    unittest.main()
