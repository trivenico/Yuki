"""Authenticated learning API tests: owner isolation and explicit consent."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.learning import AuthenticatedLearningAPI


class _Auth:
    def __init__(self):
        self.users = {"token-a": SimpleNamespace(user_id="owner-a"), "token-b": SimpleNamespace(user_id="owner-b")}

    def resolve_session(self, token):
        return self.users.get(token)


class AuthenticatedLearningAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self._cleanup)
        self.downstream_calls = []
        async def downstream(scope, receive, send):
            self.downstream_calls.append(scope["path"])
            await send({"type": "http.response.start", "status": 204, "headers": []})
            await send({"type": "http.response.body", "body": b""})
        self.api = AuthenticatedLearningAPI(
            downstream, _Auth(), Path(self.temp.name) / "learning"
        )

    async def _cleanup(self):
        self.temp.cleanup()

    async def request(self, method, path, *, token="token-a", payload=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        sent = False
        async def receive():
            nonlocal sent
            if sent:
                return {"type": "http.request", "body": b"", "more_body": False}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        messages = []
        async def send(message):
            messages.append(message)
        headers = [] if token is None else [(b"authorization", f"Bearer {token}".encode())]
        await self.api(
            {"type": "http", "method": method, "path": path, "headers": headers},
            receive, send,
        )
        status = next(m["status"] for m in messages if m["type"] == "http.response.start")
        content = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
        return status, json.loads(content) if content else None

    async def test_learning_routes_require_authentication(self):
        status, body = await self.request("GET", "/v1/learning/consent", token=None)
        self.assertEqual(status, 401)
        self.assertEqual(body["error"], "authentication_required")

    async def test_consent_requires_explicit_confirmation_and_scopes_are_independent(self):
        status, _ = await self.request(
            "PUT", "/v1/learning/consent",
            payload={"scope": "local_learning", "enabled": True, "confirm": False},
        )
        self.assertEqual(status, 400)
        status, body = await self.request(
            "PUT", "/v1/learning/consent",
            payload={"scope": "local_learning", "enabled": True, "confirm": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["consent"], {
            "local_learning": True, "model_training": False,
        })

    async def test_owner_data_isolated(self):
        await self.request(
            "PUT", "/v1/learning/consent",
            payload={"scope": "local_learning", "enabled": True, "confirm": True},
        )
        status_a, body_a = await self.request("GET", "/v1/learning/consent", token="token-a")
        status_b, body_b = await self.request("GET", "/v1/learning/consent", token="token-b")
        self.assertEqual(status_a, 200)
        self.assertTrue(body_a["consent"]["local_learning"])
        self.assertEqual(status_b, 200)
        self.assertFalse(body_b["consent"]["local_learning"])

    async def test_insights_are_advisory_only(self):
        status, body = await self.request("GET", "/v1/learning/insights")
        self.assertEqual(status, 200)
        self.assertEqual(body["mode"], "deterministic_advisory")
        self.assertFalse(body["execution_enabled"])
        self.assertEqual(body["insights"], [])

    async def test_history_deletion_requires_confirmation(self):
        status, _ = await self.request("DELETE", "/v1/learning/history", payload={"confirm": False})
        self.assertEqual(status, 400)
        status, body = await self.request("DELETE", "/v1/learning/history", payload={"confirm": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["deleted"])

    async def test_unrelated_routes_pass_through(self):
        status, _ = await self.request("GET", "/v1/conversations")
        self.assertEqual(status, 204)
        self.assertEqual(self.downstream_calls, ["/v1/conversations"])


if __name__ == "__main__":
    unittest.main()
