import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.inference import AuthenticatedInferenceAPI
from core.auth import BuiltInAuthService
from core.device_agent import DeviceAgentService
from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService


class _Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b'{"delegated":true}'})


class AuthenticatedDeviceAgentAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.auth.bootstrap_admin("owner-one", "a-secure-owner-password")
        self.owner = self.auth.authenticate("owner-one", "a-secure-owner-password")
        self.auth.create_account("owner-two", "another-secure-password")
        self.other = self.auth.authenticate("owner-two", "another-secure-password")
        self.database = root / "pairing.sqlite"
        self.pairing = DevicePairingService(self.database)
        self.jobs = InferenceJobService(self.database, self.pairing)
        self.agent = DeviceAgentService(root / "agent.sqlite", self.pairing)
        challenge = self.pairing.create_pairing_challenge(self.owner.user.user_id)
        self.device = self.pairing.pair_device(challenge.code, "Yuki Windows")
        self.app = AuthenticatedInferenceAPI(
            _Downstream(), self.auth, self.pairing, self.jobs, device_agent=self.agent,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def request(self, method, path, payload=None, token=None):
        async def run():
            body = json.dumps(payload).encode() if payload is not None else b""
            consumed, sent = False, []
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.disconnect"}
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
            await self.app({"type": "http", "method": method, "path": path,
                            "headers": headers, "query_string": b""}, receive, send)
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def _heartbeat(self, token=None, sequence=1, payload=None):
        return self.request("POST", "/v1/devices/heartbeat", payload or {
            "sequence": sequence, "status": "idle",
            "capabilities": {"os": "Windows", "architecture": "x86_64", "cpu_cores": 8},
        }, token or self.device.token)

    def test_device_token_publishes_metadata_only_heartbeat(self):
        status, data = self._heartbeat()
        self.assertEqual(status, 200)
        self.assertEqual(data["device_id"], self.device.device.device_id)
        self.assertTrue(data["online"])
        self.assertNotIn("owner_id", data)
        self.assertNotIn("command", data)

    def test_owner_session_cannot_impersonate_device_heartbeat(self):
        status, body = self._heartbeat(token=self.owner.token)
        self.assertEqual((status, body["error"]), (401, "invalid_device_credential"))

    def test_heartbeat_sequence_rejects_replay(self):
        self.assertEqual(self._heartbeat(sequence=7)[0], 200)
        status, body = self._heartbeat(sequence=7)
        self.assertEqual((status, body["error"]), (400, "invalid_heartbeat"))

    def test_owner_presence_listing_includes_revoked_history_as_offline(self):
        self.assertEqual(self._heartbeat()[0], 200)
        status, body = self.request("GET", "/v1/devices", token=self.owner.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["devices"]), 1)
        self.assertTrue(body["devices"][0]["online"])
        status, body = self.request(
            "DELETE", f"/v1/devices/{self.device.device.device_id}", token=self.other.token,
        )
        self.assertEqual((status, body["error"]), (404, "not_found"))
        status, body = self.request(
            "DELETE", f"/v1/devices/{self.device.device.device_id}", token=self.owner.token,
        )
        self.assertEqual((status, body["revoked"]), (200, True))
        status, body = self.request("GET", "/v1/devices", token=self.owner.token)
        self.assertEqual(status, 200)
        self.assertTrue(body["devices"][0]["revoked"])
        self.assertFalse(body["devices"][0]["online"])
        status, body = self._heartbeat(sequence=2)
        self.assertEqual((status, body["error"]), (401, "invalid_device_credential"))

    def test_heartbeat_rejects_arbitrary_command_payload(self):
        status, body = self._heartbeat(payload={
            "sequence": 1, "status": "idle", "capabilities": {},
            "command": "whoami",
        })
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

    def test_unconfigured_agent_fails_closed(self):
        app = AuthenticatedInferenceAPI(_Downstream(), self.auth, self.pairing, self.jobs)
        old = self.app
        self.app = app
        try:
            status, body = self._heartbeat()
            self.assertEqual((status, body["error"]), (503, "device_agent_not_configured"))
        finally:
            self.app = old


if __name__ == "__main__":
    unittest.main()
