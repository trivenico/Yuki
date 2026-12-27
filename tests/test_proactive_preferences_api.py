import json
import tempfile
import unittest
from pathlib import Path

from api.proactive_preferences import AuthenticatedProactivePreferencesAPI
from core.auth import BuiltInAuthService
from core.proactive_preferences import ProactiveNotificationPreferences


class _Downstream:
    async def __call__(self, scope, receive, send):
        body = b'{"downstream":true}'
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})


class AuthenticatedProactivePreferencesAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.auth.create_account("owner-one", "a-long-test-password-123")
        self.auth.create_account("owner-two", "another-long-test-password-456")
        self.one = self.auth.authenticate("owner-one", "a-long-test-password-123")
        self.two = self.auth.authenticate("owner-two", "another-long-test-password-456")
        self.preferences = ProactiveNotificationPreferences(root / "preferences.sqlite3")
        self.downstream = _Downstream()
        self.app = AuthenticatedProactivePreferencesAPI(
            self.downstream, self.auth, self.preferences,
        )

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def request(self, path, method="GET", payload=None, token=None):
        body = json.dumps(payload or {}).encode("utf-8")
        events = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            return events.pop(0) if events else {"type": "http.disconnect"}

        async def send(event):
            sent.append(event)

        headers = []
        if token is not None:
            headers.append((b"authorization", f"Bearer {token}".encode("ascii")))
        await self.app({
            "type": "http", "method": method, "path": path,
            "headers": headers, "query_string": b"",
        }, receive, send)
        start = next(event for event in sent if event["type"] == "http.response.start")
        response_body = next(event for event in reversed(sent)
                             if event["type"] == "http.response.body")["body"]
        return start["status"], json.loads(response_body)

    async def test_preferences_require_auth_and_other_paths_pass_through(self):
        status, body = await self.request("/v1/proactive/preferences")
        self.assertEqual((status, body["error"]), (401, "authentication_required"))
        status, body = await self.request("/v1/conversations", token=self.one.token)
        self.assertEqual((status, body["downstream"]), (200, True))

    async def test_opt_in_is_explicit_and_owner_scoped(self):
        status, body = await self.request(
            "/v1/proactive/preferences", token=self.one.token,
        )
        self.assertEqual((status, body["notifications_enabled"]), (200, False))

        status, body = await self.request(
            "/v1/proactive/preferences", method="PUT",
            payload={"notifications_enabled": True}, token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (400, "explicit_notification_consent_required"))

        status, body = await self.request(
            "/v1/proactive/preferences", method="PUT",
            payload={"notifications_enabled": True, "confirm": True, "owner_id": self.two.user.user_id},
            token=self.one.token,
        )
        self.assertEqual(status, 400)

        status, body = await self.request(
            "/v1/proactive/preferences", method="PUT",
            payload={"notifications_enabled": True, "confirm": True}, token=self.one.token,
        )
        self.assertEqual((status, body["notifications_enabled"]), (200, True))
        status, body = await self.request(
            "/v1/proactive/preferences", token=self.two.token,
        )
        self.assertEqual((status, body["notifications_enabled"]), (200, False))

    async def test_non_boolean_consent_and_unknown_methods_are_rejected(self):
        status, body = await self.request(
            "/v1/proactive/preferences", method="PUT",
            payload={"notifications_enabled": 1, "confirm": True}, token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (400, "explicit_notification_consent_required"))
        status, body = await self.request(
            "/v1/proactive/preferences", method="DELETE", token=self.one.token,
        )
        self.assertEqual((status, body["error"]), (405, "method_not_allowed"))


if __name__ == "__main__":
    unittest.main()
