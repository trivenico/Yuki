import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.device_tasks import AuthenticatedDeviceTaskAPI
from core.auth import BuiltInAuthService
from core.device_pairing import DevicePairingService
from core.device_task_queue import DeviceTaskQueue


class _Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b'{"delegated":true}'})


class AuthenticatedDeviceTaskAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.auth.bootstrap_admin("owner-one", "a-secure-owner-password")
        self.owner = self.auth.authenticate("owner-one", "a-secure-owner-password")
        self.auth.create_account("owner-two", "another-secure-password")
        self.other = self.auth.authenticate("owner-two", "another-secure-password")
        database = root / "devices.sqlite"
        self.pairing = DevicePairingService(database)
        self.queue = DeviceTaskQueue(
            database, self.pairing,
            capability_authorizer=lambda owner, device, capability: capability == "workspace.read",
        )
        challenge = self.pairing.create_pairing_challenge(self.owner.user.user_id)
        self.device = self.pairing.pair_device(challenge.code, "Windows laptop")
        self.app = AuthenticatedDeviceTaskAPI(_Downstream(), self.auth, self.queue)

    def tearDown(self):
        self.tmp.cleanup()

    def request(self, method, path, payload=None, token=None, raw_body=None):
        async def run():
            body = raw_body if raw_body is not None else (json.dumps(payload).encode() if payload is not None else b"")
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

    def _enqueue(self):
        return self.request("POST", "/v1/device-tasks", {
            "task_kind": "workspace.inspect",
            "required_capability": "workspace.read",
            "target_mode": "this_device_only",
            "device_id": self.device.device.device_id,
            "payload": {"workspace_id": "selected"},
            "idempotency_key": "device-task-request-0001",
        }, self.owner.token)

    def test_owner_enqueues_and_lists_but_device_credential_cannot_impersonate_owner(self):
        status, created = self._enqueue()
        self.assertEqual(status, 201)
        task_id = created["task"]["task_id"]
        status, listed = self.request("GET", "/v1/device-tasks", token=self.owner.token)
        self.assertEqual(status, 200)
        self.assertEqual(listed["tasks"][0]["task_id"], task_id)
        status, denied = self.request("GET", "/v1/device-tasks", token=self.device.token)
        self.assertEqual((status, denied["error"]), (401, "authentication_required"))

    def test_owner_isolation_and_explicit_cancel(self):
        status, created = self._enqueue()
        task_id = created["task"]["task_id"]
        status, denied = self.request("GET", f"/v1/device-tasks/{task_id}", token=self.other.token)
        self.assertEqual((status, denied["error"]), (404, "not_found"))
        status, cancelled = self.request("POST", f"/v1/device-tasks/{task_id}/cancel", {}, self.owner.token)
        self.assertEqual((status, cancelled["cancelled"]), (200, True))
        self.assertEqual(self.queue.get_task(self.owner.user.user_id, task_id).status, "cancelled")

    def test_device_claim_and_completion_use_separate_bearer_and_lease(self):
        status, created = self._enqueue()
        task_id = created["task"]["task_id"]
        status, denied = self.request("POST", "/v1/device-tasks/claim", {}, self.owner.token)
        self.assertEqual((status, denied["error"]), (401, "invalid_device_credential"))
        status, claimed = self.request("POST", "/v1/device-tasks/claim", {}, self.device.token)
        self.assertEqual(status, 200)
        self.assertEqual(claimed["task"]["task_id"], task_id)
        self.assertEqual(claimed["task"]["payload"], {"workspace_id": "selected"})
        status, completed = self.request("POST", f"/v1/device-tasks/{task_id}/complete", {
            "lease_token": claimed["task"]["lease_token"],
            "result": {"files": ["README.md"]},
        }, self.device.token)
        self.assertEqual(status, 200)
        self.assertEqual(completed["task"]["status"], "succeeded")

    def test_default_deny_queue_does_not_dispatch(self):
        denied_queue = DeviceTaskQueue(self.queue.database_path, self.pairing)
        app = AuthenticatedDeviceTaskAPI(_Downstream(), self.auth, denied_queue)
        old = self.app
        self.app = app
        try:
            self.assertEqual(self._enqueue()[0], 201)
            status, body = self.request("POST", "/v1/device-tasks/claim", {}, self.device.token)
            self.assertEqual((status, body["task"]), (200, None))
        finally:
            self.app = old

    def test_unsupported_target_modes_and_unknown_fields_are_rejected(self):
        status, body = self.request("POST", "/v1/device-tasks", {
            "task_kind": "workspace.inspect", "required_capability": "workspace.read",
            "target_mode": "local_only", "payload": {},
            "idempotency_key": "device-task-request-0002",
        }, self.owner.token)
        self.assertEqual((status, body["error"]), (400, "invalid_request"))
        status, body = self.request("POST", "/v1/device-tasks", {
            "task_kind": "workspace.inspect", "required_capability": "workspace.read",
            "target_mode": "any_approved", "payload": {},
            "idempotency_key": "device-task-request-0003", "owner_id": self.other.user.user_id,
        }, self.owner.token)
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

    def test_duplicate_json_keys_and_nonstandard_constants_are_rejected(self):
        for raw in (
            b'{"task_kind":"workspace.inspect","task_kind":"shell.execute"}',
            b'{"payload":{"value":NaN}}',
            b'{"payload":{"value":Infinity}}',
        ):
            with self.subTest(raw=raw):
                status, body = self.request(
                    "POST", "/v1/device-tasks", token=self.owner.token, raw_body=raw,
                )
                self.assertEqual((status, body["error"]), (400, "invalid_request"))

    def test_unrelated_routes_are_delegated(self):
        status, body = self.request("GET", "/healthz")
        self.assertEqual((status, body["delegated"]), (200, True))


if __name__ == "__main__":
    unittest.main()
