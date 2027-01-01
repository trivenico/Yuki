import asyncio
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from api.inference import AuthenticatedInferenceAPI
from core.auth import BuiltInAuthService
from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from core.device_resource_reservations import DeviceResourceReservationService
from unittest.mock import patch


class _Downstream:
    async def __call__(self, scope, receive, send):
        body = b'{"delegated":true}'
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})


class AuthenticatedInferenceAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.auth.bootstrap_admin("owner-one", "a-secure-owner-password")
        self.owner_one = self.auth.authenticate("owner-one", "a-secure-owner-password")
        self.auth.create_account("owner-two", "another-secure-password")
        self.owner_two = self.auth.authenticate("owner-two", "another-secure-password")
        database = root / "inference.sqlite"
        self.database = database
        self.pairing = DevicePairingService(database)
        self.jobs = InferenceJobService(database, self.pairing)
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs,
            allow_unreserved_legacy=True,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_unreserved_legacy_mode_must_be_explicit(self):
        with self.assertRaisesRegex(
            ValueError, "reservation_service_required_for_inference_api"
        ):
            AuthenticatedInferenceAPI(
                _Downstream(), self.auth, self.pairing, self.jobs
            )

    def test_job_creation_maps_malformed_unicode_to_invalid_request(self):
        paired = self._pair_device()
        status, body = self.request("POST", "/v1/inference/jobs", {
            "model_id": "local/model",
            "device_id": paired["device"]["device_id"],
            "input_text": "invalid-" + chr(0xD800),
        }, self.owner_one.token)
        self.assertEqual((status, body), (400, {"error": "invalid_request"}))
        self.assertEqual(
            self.jobs.list_jobs(self.owner_one.user.user_id), [],
        )

    def test_api_rejects_inference_jobs_with_a_different_pairing_service(self):
        other_database = Path(self.tmp.name) / "other-inference.sqlite"
        other_pairing = DevicePairingService(other_database)
        other_jobs = InferenceJobService(other_database, other_pairing)

        with self.assertRaisesRegex(
            ValueError,
            "inference_jobs_must_use_configured_device_pairing_service",
        ):
            AuthenticatedInferenceAPI(
                _Downstream(), self.auth, self.pairing, other_jobs
            )

    def request(self, method, path, payload=None, token=None, peer=('192.0.2.10', 12345), *, capture_headers=False):
        async def run():
            body = json.dumps(payload).encode() if payload is not None else b""
            consumed = False
            sent = []
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.disconnect"}
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = []
            if token:
                headers.append((b"authorization", f"Bearer {token}".encode()))
            await self.app({
                "type": "http", "method": method, "path": path,
                "headers": headers, "query_string": b"", "client": peer,
            }, receive, send)
            response = (sent[0]["status"], json.loads(sent[1]["body"]))
            if capture_headers:
                return (*response, dict(sent[0].get("headers", [])))
            return response
        return asyncio.run(run())

    def _pair_device(self, session=None):
        status, challenge = self.request(
            "POST", "/v1/devices/pairing-challenges", {}, session or self.owner_one.token
        )
        self.assertEqual(status, 201)
        status, paired = self.request("POST", "/v1/devices/pair", {
            "code": challenge["code"], "name": "local-worker",
        })
        self.assertEqual(status, 201)
        return paired

    def test_pairing_challenge_creation_is_rate_limited_by_api(self):
        for _ in range(10):
            status, _ = self.request(
                "POST", "/v1/devices/pairing-challenges", {},
                self.owner_one.token,
            )
            self.assertEqual(status, 201)

        status, body = self.request(
            "POST", "/v1/devices/pairing-challenges", {},
            self.owner_one.token,
        )
        self.assertEqual((status, body), (
            429, {"error": "pairing_rate_limited"},
        ))

    def test_invalid_pairing_attempts_are_rate_limited_by_api(self):
        for _ in range(20):
            status, body = self.request("POST", "/v1/devices/pair", {
                "code": "invalid-pairing-code", "name": "untrusted",
            })
            self.assertEqual((status, body), (
                401, {"error": "invalid_pairing_challenge"},
            ))

        status, body = self.request("POST", "/v1/devices/pair", {
            "code": "invalid-pairing-code", "name": "untrusted",
        })
        self.assertEqual((status, body), (
            429, {"error": "pairing_rate_limited"},
        ))

        challenge_status, challenge = self.request(
            "POST", "/v1/devices/pairing-challenges", {},
            self.owner_one.token,
        )
        self.assertEqual(challenge_status, 201)
        other_peer_status, paired = self.request(
            "POST", "/v1/devices/pair", {
                "code": challenge["code"], "name": "other-source-worker",
            },
            peer=("192.0.2.11", 12345),
        )
        self.assertEqual(other_peer_status, 201)
        self.assertEqual(paired["device"]["name"], "other-source-worker")

    def test_pairing_secret_responses_are_not_cacheable(self):
        challenge_status, challenge, challenge_headers = self.request(
            "POST", "/v1/devices/pairing-challenges", {},
            self.owner_one.token, capture_headers=True,
        )
        self.assertEqual(challenge_status, 201)
        self.assertEqual(challenge_headers.get(b"cache-control"), b"no-store")

        pair_status, paired, pair_headers = self.request(
            "POST", "/v1/devices/pair", {
                "code": challenge["code"], "name": "cache-test-worker",
            }, capture_headers=True,
        )
        self.assertEqual(pair_status, 201)
        self.assertTrue(paired["device_token"])
        self.assertEqual(pair_headers.get(b"cache-control"), b"no-store")

    def test_owner_authentication_and_one_time_device_pairing(self):
        status, body = self.request("POST", "/v1/devices/pairing-challenges", {})
        self.assertEqual((status, body["error"]), (401, "authentication_required"))
        paired = self._pair_device()
        self.assertTrue(paired["device"]["device_id"].startswith("dev_"))
        self.assertNotIn("owner_id", paired["device"])
        status, body = self.request("POST", "/v1/devices/pair", {
            "code": "x" * 43, "name": "replay",
        })
        self.assertEqual((status, body["error"]), (401, "invalid_pairing_challenge"))

    def test_cancel_route_runs_bounded_reservation_release_reconciliation(self):
        class TestCipher:
            def encrypt(self, plaintext, *, associated_data):
                return "test-key", associated_data + b"\\x00" + plaintext
            def decrypt(self, key_id, ciphertext, *, associated_data):
                prefix = associated_data + b"\\x00"
                if key_id != "test-key" or not ciphertext.startswith(prefix):
                    raise ValueError("associated_data_mismatch")
                return ciphertext[len(prefix):]

        paired = self._pair_device()
        reservations = DeviceResourceReservationService(
            str(Path(self.tmp.name) / "reservations.sqlite"),
            self.auth, self.pairing,
        )
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=TestCipher(),
            reservation_service=reservations,
        )
        job = jobs.create_job(
            self.owner_one.user.user_id, model_id="local/model",
            device_id=paired["device"]["device_id"], input_text="cancel me",
        )
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, jobs,
            reservation_service=reservations,
        )

        with patch.object(
            jobs, "reconcile_pending_reservation_releases",
            wraps=jobs.reconcile_pending_reservation_releases,
        ) as reconcile:
            status, body = self.request(
                "POST", f"/v1/inference/jobs/{job.job_id}/cancel",
                token=self.owner_one.token,
            )

        self.assertEqual((status, body), (200, {"cancelled": True}))
        reconcile.assert_called_once_with(reservations, limit=100)

        second_job = jobs.create_job(
            self.owner_one.user.user_id, model_id="local/model",
            device_id=paired["device"]["device_id"], input_text="release outcome unknown",
        )
        with patch.object(
            jobs, "reconcile_pending_reservation_releases",
            side_effect=RuntimeError("reservation store temporarily unavailable"),
        ):
            status, body = self.request(
                "POST", f"/v1/inference/jobs/{second_job.job_id}/cancel",
                token=self.owner_one.token,
            )
        self.assertEqual((status, body), (
            503, {"cancelled": True, "reservation_release_pending": True},
        ))

    def test_job_admission_fails_closed_until_reservation_binding_is_available(self):
        paired = self._pair_device()

        class TestCipher:
            def encrypt(self, plaintext, *, associated_data):
                return "test-key", associated_data + b"\x00" + plaintext

            def decrypt(self, key_id, ciphertext, *, associated_data):
                prefix = associated_data + b"\x00"
                if key_id != "test-key" or not ciphertext.startswith(prefix):
                    raise ValueError("associated_data_mismatch")
                return ciphertext[len(prefix):]

        reservations = DeviceResourceReservationService(
            str(Path(self.tmp.name) / "admission-reservations.sqlite"),
            self.auth, self.pairing,
        )
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=TestCipher(),
            reservation_service=reservations,
        )
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, jobs,
            reservation_service=reservations,
        )

        with patch.object(jobs, "create_job", wraps=jobs.create_job) as create_job:
            status, body = self.request("POST", "/v1/inference/jobs", {
                "model_id": "local/model",
                "device_id": paired["device"]["device_id"],
                "input_text": "must not become an unclaimable job",
            }, self.owner_one.token)

        self.assertEqual((status, body), (
            503, {"error": "reservation_bound_admission_unavailable"},
        ))
        create_job.assert_not_called()
        self.assertEqual(jobs.list_jobs(self.owner_one.user.user_id), [])

    def test_retry_fails_closed_when_reservation_binding_is_required(self):
        paired = self._pair_device()

        class TestCipher:
            def encrypt(self, plaintext, *, associated_data):
                return "test-key", associated_data + b"\\x00" + plaintext

            def decrypt(self, key_id, ciphertext, *, associated_data):
                prefix = associated_data + b"\\x00"
                if key_id != "test-key" or not ciphertext.startswith(prefix):
                    raise ValueError("associated_data_mismatch")
                return ciphertext[len(prefix):]

        reservations = DeviceResourceReservationService(
            str(Path(self.tmp.name) / "retry-reservations.sqlite"),
            self.auth, self.pairing,
        )
        jobs = InferenceJobService(
            self.database, self.pairing, cipher=TestCipher(),
            reservation_service=reservations,
        )
        source = jobs.create_job(
            self.owner_one.user.user_id, model_id="local/model",
            device_id=paired["device"]["device_id"], input_text="retry safely",
        )
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET status='failed', error_code='provider_error' WHERE job_id=?",
                (source.job_id,),
            )
            db.commit()
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, jobs,
            reservation_service=reservations,
        )

        with patch.object(jobs, "retry_job", wraps=jobs.retry_job) as retry_job:
            status, body = self.request(
                "POST", f"/v1/inference/jobs/{source.job_id}/retry", {},
                self.owner_one.token,
            )

        self.assertEqual((status, body), (
            503, {"error": "reservation_bound_admission_unavailable"},
        ))
        retry_job.assert_not_called()
        self.assertEqual(
            [job.job_id for job in jobs.list_jobs(self.owner_one.user.user_id)],
            [source.job_id],
        )

    def test_owner_scoped_job_lifecycle_and_separate_worker_credential(self):
        paired = self._pair_device()
        device_id, device_token = paired["device"]["device_id"], paired["device_token"]
        status, body = self.request("POST", "/v1/inference/jobs", {
            "model_id": "local/model", "device_id": device_id, "input_text": "hello worker",
            "owner_id": self.owner_two.user.user_id,
        }, self.owner_one.token)
        self.assertEqual((status, body["error"]), (400, "invalid_request"))
        status, body = self.request("POST", "/v1/inference/jobs", {
            "model_id": "local/model", "device_id": device_id, "input_text": "hello worker",
        }, self.owner_one.token)
        self.assertEqual(status, 201)
        job_id = body["job"]["job_id"]
        self.assertNotIn("input_text", body["job"])
        status, body = self.request("GET", f"/v1/inference/jobs/{job_id}", token=self.owner_two.token)
        self.assertEqual((status, body["error"]), (404, "not_found"))

        status, body = self.request("POST", "/v1/inference/claim", {}, device_token)
        self.assertEqual(status, 200)
        claimed = body["job"]
        self.assertEqual(set(claimed), {"job_id", "model_id", "input_text", "lease_expires_at", "lease_token"})
        self.assertEqual(claimed["input_text"], "hello worker")
        self.assertTrue(claimed["lease_token"])

        status, body = self.request(
            "POST", f"/v1/inference/jobs/{job_id}/complete",
            {"lease_token": claimed["lease_token"], "result_text": "x" * 20_001}, device_token,
        )
        self.assertEqual((status, body["error"]), (413, "result_too_large"))
        status, body = self.request(
            "POST", f"/v1/inference/jobs/{job_id}/complete",
            {"lease_token": claimed["lease_token"], "result_text": "finished"}, device_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["job"]["status"], "succeeded")
        self.assertNotIn("result_text", body["job"])
        status, body = self.request("GET", f"/v1/inference/jobs/{job_id}", token=self.owner_one.token)
        self.assertEqual((status, body["job"]["result_text"]), (200, "finished"))
        status, body = self.request("GET", "/v1/inference/jobs", token=self.owner_one.token)
        self.assertEqual(status, 200)
        self.assertNotIn("result_text", body["jobs"][0])

    def test_owner_can_explicitly_retry_expired_job_with_new_lineage(self):
        paired = self._pair_device()
        device_id, device_token = paired["device"]["device_id"], paired["device_token"]
        status, created = self.request("POST", "/v1/inference/jobs", {
            "model_id": "local/model", "device_id": device_id, "input_text": "retry me",
        }, self.owner_one.token)
        self.assertEqual(status, 201)
        original_id = created["job"]["job_id"]

        status, claimed = self.request("POST", "/v1/inference/claim", {}, device_token)
        self.assertEqual(status, 200)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute(
                "UPDATE inference_jobs SET lease_expires_at=? WHERE job_id=?",
                ("2000-01-01T00:00:00+00:00", original_id),
            )
            db.commit()
        status, empty = self.request("POST", "/v1/inference/claim", {}, device_token)
        self.assertEqual((status, empty["job"]), (200, None))

        status, denied = self.request(
            "POST", f"/v1/inference/jobs/{original_id}/retry", {}, self.owner_two.token,
        )
        self.assertEqual((status, denied["error"]), (404, "not_found"))

        status, retried = self.request(
            "POST", f"/v1/inference/jobs/{original_id}/retry", {}, self.owner_one.token,
        )
        self.assertEqual(status, 201)
        self.assertNotEqual(retried["job"]["job_id"], original_id)
        self.assertEqual(retried["job"]["retry_of_job_id"], original_id)
        self.assertEqual(retried["job"]["status"], "queued")
        self.assertIsNone(retried["job"]["error_code"])
        original = self.jobs.get_job(self.owner_one.user.user_id, original_id)
        self.assertEqual(original.status, "failed")
        self.assertEqual(original.error_code, "lease_expired")

    def test_worker_can_renew_only_its_live_claim(self):
        paired = self._pair_device()
        device_id, device_token = paired["device"]["device_id"], paired["device_token"]
        status, body = self.request("POST", "/v1/inference/jobs", {
            "model_id": "local/model", "device_id": device_id, "input_text": "long task",
        }, self.owner_one.token)
        self.assertEqual(status, 201)
        job_id = body["job"]["job_id"]

        status, body = self.request("POST", "/v1/inference/claim", {}, device_token)
        self.assertEqual(status, 200)
        lease_token = body["job"]["lease_token"]

        status, renewed = self.request(
            "POST", f"/v1/inference/worker/jobs/{job_id}/renew",
            {"lease_token": lease_token}, device_token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(renewed["job_id"], job_id)
        self.assertTrue(renewed["lease_expires_at"])

        status, rejected = self.request(
            "POST", f"/v1/inference/worker/jobs/{job_id}/renew",
            {"lease_token": "z" * 43}, device_token,
        )
        self.assertEqual((status, rejected["error"]), (409, "lease_rejected"))

    def test_worker_completion_rejects_unencodable_result_without_completing_job(self):
        paired = self._pair_device()
        job = self.jobs.create_job(
            self.owner_one.user.user_id, model_id="local/model",
            device_id=paired["device"]["device_id"], input_text="unicode-boundary",
        )
        claimed_status, claimed = self.request(
            "POST", "/v1/inference/claim", {}, paired["device_token"]
        )
        self.assertEqual(claimed_status, 200)
        lease_token = claimed["job"]["lease_token"]

        status, body = self.request(
            "POST", f"/v1/inference/jobs/{job.job_id}/complete",
            {"lease_token": lease_token, "result_text": "\ud800"},
            paired["device_token"],
        )
        self.assertEqual((status, body), (400, {"error": "invalid_request"}))
        self.assertEqual(
            self.jobs.get_job(self.owner_one.user.user_id, job.job_id).status,
            "running",
        )

        status, body = self.request(
            "POST", f"/v1/inference/jobs/{job.job_id}/complete",
            {"lease_token": lease_token, "result_text": "valid result"},
            paired["device_token"],
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["job"]["status"], "completed")

    def test_worker_completion_rejects_malformed_lease_tokens_and_error_codes(self):
        paired = self._pair_device()
        device_id, device_token = paired["device"]["device_id"], paired["device_token"]
        status, body = self.request("POST", "/v1/inference/jobs", {
            "model_id": "local/model", "device_id": device_id, "input_text": "validate payload",
        }, self.owner_one.token)
        self.assertEqual(status, 201)
        job_id = body["job"]["job_id"]
        status, claimed = self.request("POST", "/v1/inference/claim", {}, device_token)
        self.assertEqual(status, 200)
        lease_token = claimed["job"]["lease_token"]

        status, body = self.request(
            "POST", f"/v1/inference/jobs/{job_id}/complete",
            {"lease_token": [], "result_text": "invalid token"}, device_token,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

        status, body = self.request(
            "POST", f"/v1/inference/jobs/{job_id}/complete",
            {"lease_token": lease_token, "error_code": "Invalid-Code"}, device_token,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

        status, body = self.request(
            "POST", f"/v1/inference/jobs/{job_id}/complete",
            {"lease_token": lease_token, "result_text": "valid completion"}, device_token,
        )
        self.assertEqual((status, body["job"]["status"]), (200, "succeeded"))

    def test_worker_lease_renewal_requires_device_authentication(self):
        status, body = self.request(
            "POST", "/v1/inference/worker/jobs/" + "a" * 32 + "/renew",
            {"lease_token": "x" * 43},
        )
        self.assertEqual((status, body["error"]), (401, "device_authentication_required"))

    def test_revoked_device_cannot_claim_jobs_and_owner_cannot_revoke_another_device(self):
        paired = self._pair_device()
        device_id, device_token = paired["device"]["device_id"], paired["device_token"]
        status, body = self.request("DELETE", f"/v1/devices/{device_id}", token=self.owner_two.token)
        self.assertEqual((status, body["error"]), (404, "not_found"))
        status, body = self.request("DELETE", f"/v1/devices/{device_id}", token=self.owner_one.token)
        self.assertEqual((status, body["revoked"]), (200, True))
        status, body = self.request("POST", "/v1/inference/worker/jobs/claim", {}, device_token)
        self.assertEqual((status, body["error"]), (401, "invalid_device_credential"))

    def test_device_bearer_cannot_authenticate_owner_endpoints(self):
        paired = self._pair_device()
        status, body = self.request("GET", "/v1/devices", token=paired["device_token"])
        self.assertEqual((status, body["error"]), (401, "authentication_required"))


    def test_oversized_request_body_returns_413(self):
        status, body = self.request(
            "POST", "/v1/devices/pairing-challenges",
            {"padding": "x" * 70_001}, self.owner_one.token,
        )
        self.assertEqual(status, 413)
        self.assertEqual(body, {"error": "request_body_too_large"})

    def test_unrelated_routes_are_delegated(self):
        status, body = self.request("GET", "/healthz")
        self.assertEqual((status, body["delegated"]), (200, True))

    def test_authenticated_device_heartbeat_and_owner_registry(self):
        from core.device_agent import DeviceAgentService
        agent = DeviceAgentService(self.pairing.database_path, self.pairing)
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs, device_agent=agent,
            allow_unreserved_legacy=True,
        )
        paired = self._pair_device()
        token = paired["device_token"]
        status, body = self.request("POST", "/v1/devices/heartbeat", {
            "sequence": 1, "status": "idle",
            "capabilities": {"os": "Linux", "cpu_cores": 4, "ram_total_bytes": 1024},
        }, token)
        self.assertEqual(status, 200)
        self.assertEqual(body["heartbeat"]["sequence"], 1)
        status, body = self.request("POST", "/v1/devices/heartbeat", {
            "sequence": 1, "status": "idle", "capabilities": {},
        }, token)
        self.assertEqual((status, body["error"]), (409, "heartbeat_rejected"))
        status, body = self.request("GET", "/v1/devices/registry", token=self.owner_one.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["devices"]), 1)
        status, body = self.request("GET", "/v1/devices/registry", token=self.owner_two.token)
        self.assertEqual((status, body["devices"]), (200, []))

    def test_revoked_device_history_is_owner_scoped_and_non_secret(self):
        from core.device_agent import DeviceAgentService
        agent = DeviceAgentService(self.pairing.database_path, self.pairing)
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs, device_agent=agent,
            allow_unreserved_legacy=True,
        )
        paired = self._pair_device()
        device_id = paired["device"]["device_id"]
        status, heartbeat = self.request("POST", "/v1/devices/heartbeat", {
            "sequence": 1, "status": "idle", "capabilities": {},
        }, paired["device_token"])
        self.assertEqual(status, 200)

        status, revoked = self.request(
            "DELETE", f"/v1/devices/{device_id}", token=self.owner_one.token,
        )
        self.assertEqual((status, revoked["revoked"]), (200, True))

        status, active = self.request(
            "GET", "/v1/devices/registry", token=self.owner_one.token,
        )
        self.assertEqual((status, active["devices"]), (200, []))
        status, history = self.request(
            "GET", "/v1/devices/registry/history", token=self.owner_one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(history["devices"]), 1)
        record = history["devices"][0]
        self.assertEqual(record["device_id"], device_id)
        self.assertTrue(record["revoked"])
        self.assertIsNotNone(record["revoked_at"])
        self.assertFalse(record["online"])
        self.assertEqual(record["sequence"], 1)
        self.assertNotIn("token", record)
        self.assertNotIn("token_hash", record)

        status, other_owner = self.request(
            "GET", "/v1/devices/registry/history", token=self.owner_two.token,
        )
        self.assertEqual((status, other_owner["devices"]), (200, []))

    def test_device_history_includes_pairings_without_heartbeat(self):
        from core.device_agent import DeviceAgentService
        agent = DeviceAgentService(self.pairing.database_path, self.pairing)
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs, device_agent=agent,
            allow_unreserved_legacy=True,
        )
        paired = self._pair_device()
        status, history = self.request(
            "GET", "/v1/devices/registry/history", token=self.owner_one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(history["devices"]), 1)
        record = history["devices"][0]
        self.assertEqual(record["device_id"], paired["device"]["device_id"])
        self.assertFalse(record["revoked"])
        self.assertFalse(record["online"])
        self.assertIsNone(record["sequence"])
        self.assertIsNone(record["last_seen_at"])
        self.assertEqual(record["capabilities"], {})

    def test_device_history_is_bounded_to_latest_hundred_records(self):
        from core.device_agent import DeviceAgentService
        agent = DeviceAgentService(self.pairing.database_path, self.pairing)
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs, device_agent=agent,
            allow_unreserved_legacy=True,
        )
        owner_id = self.owner_one.user.user_id
        with closing(sqlite3.connect(self.database)) as db:
            db.executemany(
                """
                INSERT INTO paired_devices(
                    device_id,owner_id,name,token_hash,created_at,last_seen_at,revoked_at
                ) VALUES(?,?,?,?,?,?,?)
                """,
                [
                    (
                        f"dev_history_{index:03d}", owner_id, f"history-{index}",
                        f"{index:064x}", "2026-12-22T00:00:00+00:00", None, None,
                    )
                    for index in range(101)
                ],
            )
            db.commit()
        status, history = self.request(
            "GET", "/v1/devices/registry/history", token=self.owner_one.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(history["devices"]), 100)
        self.assertNotIn("dev_history_100", {
            record["device_id"] for record in history["devices"]
        })

    def test_heartbeat_requires_device_bearer_and_registry_requires_owner_session(self):
        from core.device_agent import DeviceAgentService
        agent = DeviceAgentService(self.pairing.database_path, self.pairing)
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs, device_agent=agent,
            allow_unreserved_legacy=True,
        )
        status, body = self.request("POST", "/v1/devices/heartbeat", {
            "sequence": 1, "status": "idle", "capabilities": {},
        })
        self.assertEqual((status, body["error"]), (401, "device_authentication_required"))
        status, body = self.request("GET", "/v1/devices/registry")
        self.assertEqual((status, body["error"]), (401, "authentication_required"))



    def test_bearer_rejects_duplicate_authorization_headers(self):
        scope = {
            "headers": [
                (b"authorization", b"Bearer first-credential"),
                (b"Authorization", b"Bearer second-credential"),
            ],
        }
        self.assertIsNone(AuthenticatedInferenceAPI._bearer(scope))

    def test_bearer_accepts_exactly_one_authorization_header(self):
        scope = {"headers": [(b"authorization", b"Bearer one-credential")]}
        self.assertEqual(
            AuthenticatedInferenceAPI._bearer(scope),
            "one-credential",
        )

    def test_bearer_rejects_whitespace_and_malformed_credentials(self):
        invalid_values = (
            b"Bearer padded-token ",
            b"Bearer token-with embedded-space",
            b"Bearer token-with\ttab",
            b"Basic token-value",
            b"Bearer",
        )
        for value in invalid_values:
            with self.subTest(value=value):
                scope = {"headers": [(b"authorization", value)]}
                self.assertIsNone(AuthenticatedInferenceAPI._bearer(scope))

if __name__ == "__main__":
    unittest.main()
