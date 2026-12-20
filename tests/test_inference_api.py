import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.inference import AuthenticatedInferenceAPI
from core.auth import BuiltInAuthService
from core.device_pairing import DevicePairingService
from core.device_agent import DeviceAgentService
from core.inference_jobs import InferenceJobService
from core.device_resource_reservations import DeviceResourceReservationService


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
        self.pairing = DevicePairingService(database)
        self.jobs = InferenceJobService(database, self.pairing)
        self.app = AuthenticatedInferenceAPI(_Downstream(), self.auth, self.pairing, self.jobs)

    def tearDown(self):
        self.tmp.cleanup()

    def request(
        self, method, path, payload=None, token=None, *,
        client=("127.0.0.1", 43210), extra_headers=(),
    ):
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
            tokens = token if isinstance(token, (list, tuple)) else ([token] if token else [])
            headers = [(b"authorization", f"Bearer {value}".encode()) for value in tokens]
            headers.extend(extra_headers)
            await self.app({
                "type": "http", "method": method, "path": path,
                "headers": headers, "query_string": b"",
                "client": client,
            }, receive, send)
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def request_with_headers(self, method, path, payload=None, token=None):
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
            tokens = token if isinstance(token, (list, tuple)) else ([token] if token else [])
            headers = [(b"authorization", f"Bearer {value}".encode()) for value in tokens]
            await self.app({
                "type": "http", "method": method, "path": path,
                "headers": headers, "query_string": b"",
                "client": ("127.0.0.1", 43210),
            }, receive, send)
            response_headers = {
                key.lower(): value for key, value in sent[0].get("headers", [])
            }
            return sent[0]["status"], json.loads(sent[1]["body"]), response_headers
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

    def test_oversized_request_body_returns_413(self):
        status, body = self.request(
            "POST", "/v1/devices/pairing-challenges",
            {"padding": "x" * 70_001}, self.owner_one.token,
        )
        self.assertEqual((status, body["error"]), (413, "request_body_too_large"))
    def test_duplicate_authorization_headers_are_rejected(self):
        status, body = self.request(
            "GET", "/v1/devices", token=[self.owner_one.token, self.owner_one.token]
        )
        self.assertEqual((status, body["error"]), (401, "authentication_required"))

    def test_rejects_malformed_bearer_tokens(self):
        for token in ("short", " " + "x" * 32, "x" * 16 + " " + "y" * 16):
            status, body = self.request("GET", "/v1/devices", token=token)
            self.assertEqual((status, body["error"]), (401, "authentication_required"))

    def test_pairing_rate_limits_persist_and_are_scoped(self):
        for _ in range(10):
            status, _ = self.request("POST", "/v1/devices/pairing-challenges", {}, self.owner_one.token)
            self.assertEqual(status, 201)
        reopened = DevicePairingService(self.pairing.database_path)
        self.assertFalse(reopened.allow_pairing_attempt("challenge", self.owner_one.user.user_id))
        # A second owner behind the same peer cannot bypass the independent
        # per-peer issuance budget by rotating authenticated accounts.
        status, body = self.request(
            "POST", "/v1/devices/pairing-challenges", {}, self.owner_two.token,
            extra_headers=[(b"x-forwarded-for", b"203.0.113.77")],
        )
        self.assertEqual((status, body["error"]), (429, "pairing_rate_limited"))
        status, body = self.request(
            "POST", "/v1/devices/pairing-challenges", {}, self.owner_two.token,
            client=("127.0.0.2", 43210),
        )
        self.assertEqual(status, 201)
        status, body = self.request("POST", "/v1/devices/pairing-challenges", {}, self.owner_one.token)
        self.assertEqual((status, body["error"]), (429, "pairing_rate_limited"))

        for _ in range(10):
            status, _ = self.request("POST", "/v1/devices/pair", {
                "code": "x" * 43, "name": "invalid-attempt",
            })
            self.assertEqual(status, 401)
        status, body = self.request("POST", "/v1/devices/pair", {
            "code": "y" * 43, "name": "rate-limited",
        })
        self.assertEqual((status, body["error"]), (429, "pairing_rate_limited"))

    def test_pairing_secrets_and_owner_device_lists_are_never_cacheable_or_leaked(self):
        status, challenge, headers = self.request_with_headers(
            "POST", "/v1/devices/pairing-challenges", {}, self.owner_one.token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(headers.get(b"cache-control"), b"no-store")
        self.assertNotIn("code_hash", json.dumps(challenge))

        status, paired, headers = self.request_with_headers(
            "POST", "/v1/devices/pair", {
                "code": challenge["code"], "name": "secret-check-worker",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(headers.get(b"cache-control"), b"no-store")
        device_token = paired["device_token"]
        self.assertNotIn("token_hash", json.dumps(paired))

        status, listing, headers = self.request_with_headers(
            "GET", "/v1/devices", token=self.owner_one.token,
        )
        serialized = json.dumps(listing)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get(b"cache-control"), b"no-store")
        self.assertNotIn(device_token, serialized)
        self.assertNotIn("token_hash", serialized)
        self.assertNotIn("code_hash", serialized)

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
        status, body = self.request("GET", f"/v1/inference/jobs/{job_id}", token=self.owner_one.token)
        self.assertEqual((status, body["job"]["result_text"]), (200, "finished"))
        status, body = self.request("GET", "/v1/inference/jobs", token=self.owner_one.token)
        self.assertEqual(status, 200)
        self.assertNotIn("result_text", body["jobs"][0])

    def test_reserved_job_api_requires_and_uses_authenticated_owner_idempotent_capacity(self):
        ledger = DeviceResourceReservationService(
            Path(self.tmp.name) / "reservations.sqlite", pairing_service=self.pairing,
        )
        self.jobs = InferenceJobService(
            Path(self.tmp.name) / "inference.sqlite", self.pairing,
            reservation_service=ledger,
        )
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs,
        )
        paired = self._pair_device()
        device_id = paired["device"]["device_id"]
        status, body = self.request("POST", "/v1/inference/jobs", {
            "model_id": "local/model", "device_id": device_id, "input_text": "reserved",
        }, self.owner_one.token)
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

        ledger.publish_capacity(
            self.owner_one.user.user_id, device_id,
            memory_bytes=4096, cpu_millicores=4000, gpu_memory_bytes=1024,
        )
        payload = {
            "model_id": "local/model", "device_id": device_id, "input_text": "reserved",
            "memory_bytes": 512, "cpu_millicores": 500, "gpu_memory_bytes": 0,
            "idempotency_key": "api-reserved-job-1",
        }
        status, body = self.request(
            "POST", "/v1/inference/jobs", payload, self.owner_one.token,
        )
        self.assertEqual(status, 201)
        job_id = body["job"]["job_id"]
        self.assertIsNotNone(self.jobs.get_job(self.owner_one.user.user_id, job_id).reservation_id)
        status, repeated = self.request(
            "POST", "/v1/inference/jobs", payload, self.owner_one.token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(repeated["job"]["job_id"], job_id)
        status, body = self.request(
            "POST", "/v1/inference/jobs",
            dict(payload, input_text="tampered request"), self.owner_one.token,
        )
        self.assertEqual((status, body["error"]), (409, "idempotency_key_reused"))
        status, claimed = self.request(
            "POST", "/v1/inference/worker/jobs/claim", {}, paired["device_token"],
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed["job"]["job_id"], job_id)
        before = ledger.get_reservation_by_id(
            self.owner_one.user.user_id, self.jobs.get_job(self.owner_one.user.user_id, job_id).reservation_id,
        )["expires_at"]
        status, renewed = self.request(
            "POST", f"/v1/inference/worker/jobs/{job_id}/renew",
            {"lease_token": claimed["job"]["lease_token"]}, paired["device_token"],
        )
        self.assertEqual((status, renewed["renewed"]), (200, True))
        after = ledger.get_reservation_by_id(
            self.owner_one.user.user_id, self.jobs.get_job(self.owner_one.user.user_id, job_id).reservation_id,
        )["expires_at"]
        self.assertGreater(after, before)
        status, rejected = self.request(
            "POST", f"/v1/inference/worker/jobs/{job_id}/renew",
            {"lease_token": "wrong" + claimed["job"]["lease_token"]}, paired["device_token"],
        )
        self.assertEqual((status, rejected["error"]), (409, "lease_rejected"))
        status, rejected_owner = self.request(
            "POST", f"/v1/inference/worker/jobs/{job_id}/renew",
            {"lease_token": claimed["job"]["lease_token"]}, self.owner_one.token,
        )
        self.assertEqual((status, rejected_owner["error"]), (401, "invalid_device_credential"))

    def test_revoked_device_cannot_claim_jobs_and_owner_cannot_revoke_another_device(self):
        paired = self._pair_device()
        device_id, device_token = paired["device"]["device_id"], paired["device_token"]
        status, body = self.request("DELETE", f"/v1/devices/{device_id}", token=self.owner_two.token)
        self.assertEqual((status, body["error"]), (404, "not_found"))
        status, body = self.request("DELETE", f"/v1/devices/{device_id}", token=self.owner_one.token)
        self.assertEqual((status, body["revoked"]), (200, True))
        # The API must acknowledge deletion only after the durable revocation
        # intent has been completed (or leave it for the host reconciler after
        # a crash). With no separate reservation ledger configured, completion
        # is an explicit no-op compensation.
        self.assertEqual(
            self.pairing.pending_device_revocations(limit=10), [],
        )
        status, body = self.request("POST", "/v1/inference/worker/jobs/claim", {}, device_token)
        self.assertEqual((status, body["error"]), (401, "invalid_device_credential"))

    def test_authenticated_device_heartbeat_and_owner_scoped_presence_api(self):
        agent = DeviceAgentService(
            Path(self.tmp.name) / "device-agent.sqlite", self.pairing,
        )
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs,
            device_agent=agent,
        )
        paired = self._pair_device()
        token = paired["device_token"]

        status, body = self.request("POST", "/v1/devices/heartbeat", {
            "sequence": 1,
            "status": "idle",
            "capabilities": {"os": "linux", "architecture": "x86_64"},
        }, token)
        self.assertEqual(status, 200)
        self.assertEqual(body["heartbeat"]["sequence"], 1)
        self.assertTrue(body["heartbeat"]["online"])

        status, body = self.request("GET", "/v1/devices/heartbeats", token=self.owner_one.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["heartbeats"][0]["device_id"], paired["device"]["device_id"])

        status, body = self.request("POST", "/v1/devices/heartbeat", {
            "sequence": 1,
            "status": "idle",
            "capabilities": {"os": "linux"},
        }, token)
        self.assertEqual((status, body["error"]), (409, "stale_heartbeat"))

        device = self.pairing.authenticate_device(token)
        self.pairing.revoke_device(device.owner_id, paired["device"]["device_id"])
        status, body = self.request("POST", "/v1/devices/heartbeat", {
            "sequence": 2,
            "status": "idle",
            "capabilities": {"os": "linux"},
        }, token)
        self.assertEqual((status, body["error"]), (401, "invalid_device_credential"))

    def test_device_bearer_cannot_authenticate_owner_endpoints(self):
        paired = self._pair_device()
        status, body = self.request("GET", "/v1/devices", token=paired["device_token"])
        self.assertEqual((status, body["error"]), (401, "authentication_required"))

    def test_unrelated_routes_are_delegated(self):
        status, body = self.request("GET", "/healthz")
        self.assertEqual((status, body["delegated"]), (200, True))


if __name__ == "__main__":
    unittest.main()
