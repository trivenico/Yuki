import json
import tempfile
import unittest
from pathlib import Path

from api.memory import AuthenticatedMemoryAPI
from core.auth import BuiltInAuthService
from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService


class _Downstream:
    async def __call__(self, scope, receive, send):
        body = b'{"downstream":true}'
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"application/json"),
        ]})
        await send({"type": "http.response.body", "body": body})


class AuthenticatedMemoryIntelligenceAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"))
        self.auth.create_account("owner-one", "a-long-test-password-123")
        self.auth.create_account("owner-two", "another-long-test-password-456")
        self.one = self.auth.authenticate("owner-one", "a-long-test-password-123")
        self.two = self.auth.authenticate("owner-two", "another-long-test-password-456")
        self.memory = OwnerMemoryService(
            root / "memory", MemoryConsentStore(root / "memory-consent.json")
        )
        self.app = AuthenticatedMemoryAPI(_Downstream(), self.auth, self.memory)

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

    async def enable_memory(self, token):
        return await self.request(
            "/v1/memory/consent", method="PUT",
            payload={"enabled": True, "confirm": True}, token=token,
        )

    async def remember(self, token, text):
        return await self.request(
            "/v1/memory", method="POST",
            payload={"text": text, "category": "note"}, token=token,
        )

    async def test_insights_route_requires_authenticated_session(self):
        status, body = await self.request("/v1/memory/insights")
        self.assertEqual((status, body["error"]), (401, "authentication_required"))

    async def test_insights_are_owner_scoped_and_require_consent(self):
        status, body = await self.request("/v1/memory/insights", token=self.one.token)
        self.assertEqual((status, body["findings"]), (200, []))

        await self.enable_memory(self.one.token)
        first_status, first = await self.remember(
            self.one.token, "The release pipeline uses signed artifacts."
        )
        second_status, second = await self.remember(
            self.one.token, "The release pipeline uses signed artifacts."
        )
        self.assertEqual((first_status, second_status), (201, 201))

        await self.enable_memory(self.two.token)
        await self.remember(self.two.token, "A different owner's private fact.")

        status, body = await self.request("/v1/memory/insights", token=self.one.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["findings"]), 1)
        finding = body["findings"][0]
        self.assertEqual(finding["kind"], "exact_duplicate")
        self.assertEqual(
            {finding["left_memory_id"], finding["right_memory_id"]},
            {first["memory"]["id"], second["memory"]["id"]},
        )
        self.assertTrue(body["requires_human_review"])
        self.assertNotIn("text", finding)
        self.assertEqual(
            await self.request("/v1/memory/insights", token=self.two.token),
            (200, {"findings": [], "requires_human_review": True}),
        )

    async def test_revoked_consent_hides_existing_insights(self):
        await self.enable_memory(self.one.token)
        await self.remember(self.one.token, "The feature flag is enabled for production.")
        await self.remember(self.one.token, "The feature flag is disabled for production.")
        status, body = await self.request("/v1/memory/insights", token=self.one.token)
        self.assertEqual(status, 200)
        self.assertTrue(body["findings"])

        status, body = await self.request(
            "/v1/memory/consent", method="PUT",
            payload={"enabled": False, "confirm": True}, token=self.one.token,
        )
        self.assertEqual(status, 200)
        status, body = await self.request("/v1/memory/insights", token=self.one.token)
        self.assertEqual((status, body["findings"]), (200, []))


if __name__ == "__main__":
    unittest.main()
