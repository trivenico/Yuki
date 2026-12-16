import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.account_erasure import AuthenticatedAccountErasureAPI
from core.account_erasure_ledger import AccountErasureLedger
from core.auth import BuiltInAuthService


class AccountErasureAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"))
        self.auth.bootstrap_admin("owner-a", "CorrectHorseBatteryStaple!2026")
        self.auth.create_user("owner-b", "CorrectHorseBatteryStaple!2026", role="user")
        self.token_a = self.auth.authenticate("owner-a", "CorrectHorseBatteryStaple!2026").token
        self.token_b = self.auth.authenticate("owner-b", "CorrectHorseBatteryStaple!2026").token
        self.ledger = AccountErasureLedger(root / "erasure.sqlite3")
        self.delegated = []
        async def app(scope, receive, send):
            self.delegated.append(scope.get("path"))
            await self._send(send, 200, {"delegated": True})
        self.api = AuthenticatedAccountErasureAPI(app, self.auth, self.ledger)

    def tearDown(self):
        self.temp.cleanup()

    async def _send(self, send, status, payload):
        body = json.dumps(payload).encode()
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": body})

    def _call(self, path, *, method="GET", token=None, body=b""):
        messages = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []
        async def receive():
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        scope = {
            "type": "http", "method": method, "path": path,
            "headers": ([(b"authorization", ("Bearer " + token).encode())] if token else []),
        }
        asyncio.run(self.api(scope, receive, send))
        status = next(item["status"] for item in sent if item["type"] == "http.response.start")
        response_body = b"".join(item.get("body", b"") for item in sent if item["type"] == "http.response.body")
        return status, json.loads(response_body or b"{}")

    def test_status_requires_authentication_and_does_not_leak_other_owner_requests(self):
        self.assertEqual(self._call("/v1/account/erasure/status")[0], 401)
        self.ledger.create_request(
            owner_id="owner-b", idempotency_key="delete-b",
            actor_id="owner-b", policy_version="privacy-v1",
        )
        status, payload = self._call("/v1/account/erasure/status", token=self.token_a)
        self.assertEqual(status, 200)
        self.assertFalse(payload["erasure_requested"])
        self.assertEqual(payload["requests"], [])
        self.assertEqual(payload["account_access"], "active")

    def test_request_requires_explicit_confirmation_and_is_idempotent(self):
        self.assertEqual(self._call(
            "/v1/account/erasure", method="POST", token=self.token_a,
            body=b'{"confirm":false,"idempotency_key":"delete-a"}',
        )[0], 400)
        body = b'{"confirm":true,"idempotency_key":"delete-a"}'
        first_status, first = self._call("/v1/account/erasure", method="POST", token=self.token_a, body=body)
        second_status, second = self._call("/v1/account/erasure", method="POST", token=self.token_a, body=body)
        self.assertEqual(first_status, 202)
        self.assertEqual(second_status, 202)
        self.assertEqual(first["request"]["request_id"], second["request"]["request_id"])
        self.assertFalse(first["deletion_complete"])
        status, state = self._call("/v1/account/erasure/status", token=self.token_a)
        self.assertEqual(status, 200)
        self.assertTrue(state["erasure_requested"])
        self.assertEqual(state["account_access"], "blocked")
        self.assertFalse(state["deletion_complete"])

    def test_owner_identity_cannot_be_spoofed_in_request_body(self):
        status, _ = self._call(
            "/v1/account/erasure", method="POST", token=self.token_a,
            body=b'{"confirm":true,"idempotency_key":"delete-a","owner_id":"owner-b"}',
        )
        self.assertEqual(status, 400)
        self.assertFalse(self.ledger.is_owner_erasure_tombstoned(owner_id="owner-b"))

    def test_duplicate_json_keys_are_rejected(self):
        status, _ = self._call(
            "/v1/account/erasure", method="POST", token=self.token_a,
            body=b'{"confirm":true,"confirm":true,"idempotency_key":"delete-a"}',
        )
        self.assertEqual(status, 503)
        self.assertFalse(self.ledger.is_owner_erasure_tombstoned(owner_id="owner-a"))

    def test_unrelated_paths_delegate_to_existing_application(self):
        status, payload = self._call("/v1/chat", token=self.token_a)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"delegated": True})
        self.assertEqual(self.delegated, ["/v1/chat"])


if __name__ == "__main__":
    unittest.main()
