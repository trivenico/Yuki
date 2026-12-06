import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.webhook_destinations import AuthenticatedWebhookDestinationAPI
from core.auth import BuiltInAuthService
from core.webhook_destination_registry import SQLiteWebhookDestinationRegistry


class Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b""})


class WebhookDestinationAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.user = self.auth.bootstrap_admin("webhook-owner", "a secure webhook password")
        self.session = self.auth.authenticate("webhook-owner", "a secure webhook password")
        self.workspace = "ws-" + "w" * 24
        self.secrets = {}
        self.secret_counter = 0

        def store_secret(actor, workspace_id, destination_id, secret):
            self.secret_counter += 1
            ref = "secret-" + str(self.secret_counter)
            self.secrets[ref] = secret
            return ref

        self.registry = SQLiteWebhookDestinationRegistry(
            str(root / "destinations.sqlite"),
            authorize=lambda actor, action, workspace: (
                actor.user_id == self.user.user_id and workspace == self.workspace
                and action in {"integrations:manage", "integrations:read", "workspace:audit:read"}
            ),
            verify_endpoint=lambda url, challenge, secret_ref: (
                secret_ref in self.secrets and len(challenge) >= 32
            ),
            allowed_hosts={"hooks.example.test"},
        )
        self.api = AuthenticatedWebhookDestinationAPI(
            Downstream(), self.auth, self.registry,
            store_secret=store_secret,
            delete_secret=lambda ref: self.secrets.pop(ref, None),
        )

    def request(self, method, path, payload=None, token=None):
        async def run():
            sent, consumed = [], False
            body = json.dumps(payload).encode() if payload is not None else b""
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.disconnect"}
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = [] if token is None else [(b"authorization", ("Bearer " + token).encode())]
            await self.api(
                {"type": "http", "method": method, "path": path, "headers": headers},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def test_register_list_rotate_disable_and_audit(self):
        base = f"/v1/workspaces/{self.workspace}/integrations/webhooks"
        status, body = self.request("POST", base, {
            "destination_id": "ops-alerts",
            "endpoint_url": "https://hooks.example.test/yuki/alerts",
            "secret": "s" * 40,
        }, self.session.token)
        self.assertEqual(status, 201, body)
        self.assertEqual(body["destination"]["status"], "active")
        self.assertNotIn("secret", json.dumps(body))
        self.assertNotIn("secret_id", json.dumps(body))
        self.assertEqual(len(self.secrets), 1)

        status, body = self.request("GET", base, token=self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["destinations"][0]["destination_id"], "ops-alerts")

        status, body = self.request("POST", base + "/ops-alerts/rotate-secret", {
            "secret": "r" * 40,
        }, self.session.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.secrets), 1)
        binding = self.registry.resolve_for_trusted_delivery(
            workspace_id=self.workspace, destination_id="ops-alerts",
        )
        self.assertEqual(self.secrets[binding["secret_id"]], "r" * 40)

        status, body = self.request("DELETE", base + "/ops-alerts", token=self.session.token)
        self.assertEqual(status, 200)
        self.assertTrue(body["disabled"])
        self.assertEqual(self.secrets, {})
        self.assertIsNone(self.registry.resolve_for_trusted_delivery(
            workspace_id=self.workspace, destination_id="ops-alerts",
        ))

        status, body = self.request(
            "GET", f"/v1/workspaces/{self.workspace}/integrations/webhooks/audit",
            token=self.session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            {event["action"] for event in body["events"]},
            {"destination.verified", "destination.secret_rotated", "destination.disabled"},
        )

    def test_authentication_and_strict_payloads(self):
        base = f"/v1/workspaces/{self.workspace}/integrations/webhooks"
        status, body = self.request("GET", base)
        self.assertEqual(status, 401)
        status, body = self.request("POST", base, {
            "destination_id": "ops-alerts",
            "endpoint_url": "https://hooks.example.test/path",
            "secret": "s" * 40,
            "workspace_id": self.workspace,
        }, self.session.token)
        self.assertEqual(status, 400)
        self.assertEqual(self.secrets, {})

    def test_failed_registration_verification_cleans_up_host_secret(self):
        original = self.registry._verify
        self.registry._verify = lambda *args: False
        base = f"/v1/workspaces/{self.workspace}/integrations/webhooks"
        status, body = self.request("POST", base, {
            "destination_id": "ops-alerts",
            "endpoint_url": "https://hooks.example.test/yuki/alerts",
            "secret": "s" * 40,
        }, self.session.token)
        self.assertEqual(status, 409)
        self.assertEqual(self.secrets, {})
        self.registry._verify = original


if __name__ == "__main__":
    unittest.main()
