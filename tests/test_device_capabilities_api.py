"""Authentication and ownership tests for device capability management API."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.device_capabilities import AuthenticatedDeviceCapabilityAPI
from core.auth import BuiltInAuthService
from core.device_capability_grants import DeviceCapabilityGrantStore
from core.device_pairing import DevicePairingService


class _Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b'{"delegated":true}'})


class AuthenticatedDeviceCapabilityAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.auth.bootstrap_admin("owner-one", "a-secure-owner-password")
        self.owner = self.auth.authenticate("owner-one", "a-secure-owner-password")
        self.auth.create_account("owner-two", "another-secure-password")
        self.other = self.auth.authenticate("owner-two", "another-secure-password")
        self.database = root / "devices.sqlite"
        self.pairing = DevicePairingService(self.database)
        challenge = self.pairing.create_pairing_challenge(self.owner.user.user_id)
        self.device = self.pairing.pair_device(challenge.code, "Windows laptop")
        self.other_challenge = self.pairing.create_pairing_challenge(self.other.user.user_id)
        self.other_device = self.pairing.pair_device(self.other_challenge.code, "Other PC")
        self.grants = DeviceCapabilityGrantStore(
            self.database, self.pairing, allowed_capabilities={"workspace.read"},
        )
        self.app = AuthenticatedDeviceCapabilityAPI(_Downstream(), self.auth, self.grants)

    def tearDown(self):
        self.temp.cleanup()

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

    def test_owner_grants_lists_audits_and_revokes_exact_capability(self):
        status, created = self.request("POST", "/v1/device-capabilities", {
            "device_id": self.device.device.device_id,
            "capability": "workspace.read",
            "expires_in_seconds": 600,
        }, self.owner.token)
        self.assertEqual(status, 201)
        grant_id = created["grant"]["grant_id"]
        self.assertTrue(self.grants.is_authorized(
            self.owner.user.user_id, self.device.device.device_id, "workspace.read",
        ))
        status, listed = self.request("GET", "/v1/device-capabilities", token=self.owner.token)
        self.assertEqual((status, listed["grants"][0]["grant_id"]), (200, grant_id))
        status, audit = self.request("GET", "/v1/device-capabilities/audit", token=self.owner.token)
        self.assertEqual((status, audit["events"][0]["event_type"]), (200, "grant_created"))
        status, revoked = self.request(
            "POST", f"/v1/device-capabilities/{grant_id}/revoke", {}, self.owner.token,
        )
        self.assertEqual((status, revoked["revoked"]), (200, True))
        self.assertFalse(self.grants.is_authorized(
            self.owner.user.user_id, self.device.device.device_id, "workspace.read",
        ))

    def test_session_owner_is_derived_not_supplied_by_request(self):
        status, denied = self.request("POST", "/v1/device-capabilities", {
            "owner_id": self.other.user.user_id,
            "device_id": self.other_device.device.device_id,
            "capability": "workspace.read",
            "expires_in_seconds": 600,
        }, self.owner.token)
        self.assertEqual((status, denied["error"]), (400, "invalid_request"))
        self.assertEqual(self.grants.list_grants(self.other.user.user_id), [])

    def test_other_owner_cannot_grant_to_foreign_device(self):
        status, denied = self.request("POST", "/v1/device-capabilities", {
            "device_id": self.other_device.device.device_id,
            "capability": "workspace.read",
            "expires_in_seconds": 600,
        }, self.owner.token)
        self.assertEqual((status, denied["error"]), (404, "device_not_found"))

    def test_unreviewed_capability_is_denied(self):
        status, denied = self.request("POST", "/v1/device-capabilities", {
            "device_id": self.device.device.device_id,
            "capability": "filesystem.root",
            "expires_in_seconds": 600,
        }, self.owner.token)
        self.assertEqual((status, denied["error"]), (403, "capability_not_approved"))

    def test_empty_allowlist_fails_closed_and_missing_auth_is_rejected(self):
        closed = DeviceCapabilityGrantStore(self.database, self.pairing)
        app = AuthenticatedDeviceCapabilityAPI(_Downstream(), self.auth, closed)
        previous = self.app
        self.app = app
        try:
            status, denied = self.request("POST", "/v1/device-capabilities", {
                "device_id": self.device.device.device_id,
                "capability": "workspace.read",
                "expires_in_seconds": 600,
            }, self.owner.token)
            self.assertEqual((status, denied["error"]), (403, "capability_not_approved"))
            status, denied = self.request("GET", "/v1/device-capabilities")
            self.assertEqual((status, denied["error"]), (401, "authentication_required"))
        finally:
            self.app = previous

    def test_prefix_lookalike_route_is_delegated(self):
        status, body = self.request("GET", "/v1/device-capabilities-evil")
        self.assertEqual((status, body["delegated"]), (200, True))

    def test_duplicate_json_keys_and_nonstandard_constants_are_rejected(self):
        async def raw_request(raw):
            sent = []
            consumed = False
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.disconnect"}
                consumed = True
                return {"type": "http.request", "body": raw, "more_body": False}
            async def send(message):
                sent.append(message)
            await self.app({
                "type": "http", "method": "POST", "path": "/v1/device-capabilities",
                "headers": [(b"authorization", f"Bearer {self.owner.token}".encode())],
                "query_string": b"",
            }, receive, send)
            return sent[0]["status"], json.loads(sent[1]["body"])

        duplicate_status, duplicate = asyncio.run(raw_request(
            b'{"device_id":"one","device_id":"two","capability":"workspace.read","expires_in_seconds":600}'
        ))
        constant_status, constant = asyncio.run(raw_request(
            b'{"device_id":"one","capability":"workspace.read","expires_in_seconds":NaN}'
        ))
        self.assertEqual((duplicate_status, duplicate["error"]), (400, "invalid_request"))
        self.assertEqual((constant_status, constant["error"]), (400, "invalid_request"))

    def test_unrelated_routes_are_delegated(self):
        status, body = self.request("GET", "/healthz")
        self.assertEqual((status, body["delegated"]), (200, True))


if __name__ == "__main__":
    unittest.main()
