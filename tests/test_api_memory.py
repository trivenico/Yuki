import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.memory import AuthenticatedMemoryAPI
from companion.memory import MemoryConsentStore
from core.auth import BuiltInAuthService
from core.owner_memory_service import OwnerMemoryService


class AuthenticatedMemoryAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.auth.create_account("owner_one", "correct-horse-battery-staple")
        self.auth.create_account("owner_two", "another-correct-password")
        self.token_one = self.auth.authenticate("owner_one", "correct-horse-battery-staple").token
        self.token_two = self.auth.authenticate("owner_two", "another-correct-password").token
        self.memory = OwnerMemoryService(root / "memory", MemoryConsentStore(root / "consent.json"))
        self.api = AuthenticatedMemoryAPI(self._downstream, self.auth, self.memory)

    async def _downstream(self, scope, receive, send):
        await self._respond(send, 404, {"error": "not_found"})

    async def _request(self, method, path, *, token=None, payload=None, headers=None, raw_body=None):
        body = raw_body if raw_body is not None else (
            json.dumps(payload).encode("utf-8") if payload is not None else b""
        )
        events = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []
        async def receive():
            return events.pop(0)
        async def send(message):
            sent.append(message)
        request_headers = list(headers or [])
        if token is not None:
            request_headers.append((b"authorization", f"Bearer {token}".encode("ascii")))
        await self.api(
            {"type": "http", "method": method, "path": path, "headers": request_headers},
            receive, send,
        )
        start = next(item for item in sent if item["type"] == "http.response.start")
        response = next(item for item in sent if item["type"] == "http.response.body")
        return start["status"], json.loads(response["body"])

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload).encode()
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": body})

    def test_authentication_and_consent_default_off(self):
        status, body = asyncio.run(self._request("GET", "/v1/memory/consent"))
        self.assertEqual(status, 401)
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory/consent", token=self.token_one
        ))
        self.assertEqual((status, body), (200, {"enabled": False}))
        status, _ = asyncio.run(self._request(
            "POST", "/v1/memory", token=self.token_one,
            payload={"text": "private preference", "category": "preference"},
        ))
        self.assertEqual(status, 403)

    def test_owner_isolation_opt_in_delete_and_erase(self):
        status, body = asyncio.run(self._request(
            "PUT", "/v1/memory/consent", token=self.token_one,
            payload={"enabled": True, "confirm": True},
        ))
        self.assertEqual((status, body), (200, {"enabled": True}))
        status, body = asyncio.run(self._request(
            "POST", "/v1/memory", token=self.token_one,
            payload={"text": "Prefers concise technical answers", "category": "preference"},
        ))
        self.assertEqual(status, 201)
        memory_id = body["memory"]["id"]
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory", token=self.token_two,
        ))
        self.assertEqual((status, body), (200, {"memories": []}))
        status, body = asyncio.run(self._request(
            "DELETE", f"/v1/memory/{memory_id}", token=self.token_one,
        ))
        self.assertEqual((status, body), (200, {"deleted": True}))
        asyncio.run(self._request(
            "POST", "/v1/memory", token=self.token_one,
            payload={"text": "another preference", "category": "preference"},
        ))
        status, body = asyncio.run(self._request(
            "DELETE", "/v1/memory", token=self.token_one, payload={"confirm": True},
        ))
        self.assertEqual((status, body), (200, {"deleted": 1}))
        self.assertEqual(self.memory.status(self.auth.resolve_session(self.token_one)), {"enabled": False})

    def test_duplicate_authorization_headers_are_rejected(self):
        status, _ = asyncio.run(self._request(
            "GET", "/v1/memory/consent", token=self.token_one,
            headers=[(b"authorization", f"Bearer {self.token_two}".encode("ascii"))],
        ))
        self.assertEqual(status, 401)

    def test_oversized_body_is_rejected(self):
        status, body = asyncio.run(self._request(
            "POST", "/v1/memory", token=self.token_one, raw_body=b"x" * 8001,
        ))
        self.assertEqual(status, 413)
        self.assertEqual(body, {"error": "request_too_large"})

    def test_contradiction_endpoint_returns_owner_scoped_review_candidates(self):
        status, _ = asyncio.run(self._request(
            "PUT", "/v1/memory/consent", token=self.token_one,
            payload={"enabled": True, "confirm": True},
        ))
        self.assertEqual(status, 200)
        owner = self.auth.resolve_session(self.token_one)
        first = self.memory.remember(owner, "The feature flag is enabled for production.")
        second = self.memory.remember(owner, "The feature flag is disabled for production.")
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory/contradictions", token=self.token_one,
        ))
        self.assertEqual(status, 200)
        self.assertTrue(body["requires_human_review"])
        self.assertEqual(len(body["candidates"]), 1)
        candidate = body["candidates"][0]
        self.assertEqual(
            {candidate["left_id"], candidate["right_id"]},
            {first["id"], second["id"]},
        )
        self.assertIn("opposing_terms", candidate["signals"])
        self.assertNotIn("text", candidate)

    def test_contradiction_endpoint_is_empty_without_consent_and_owner_isolated(self):
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory/contradictions", token=self.token_one,
        ))
        self.assertEqual((status, body), (200, {
            "candidates": [], "requires_human_review": True,
        }))
        status, _ = asyncio.run(self._request(
            "PUT", "/v1/memory/consent", token=self.token_one,
            payload={"enabled": True, "confirm": True},
        ))
        self.assertEqual(status, 200)
        owner = self.auth.resolve_session(self.token_one)
        self.memory.remember(owner, "The deployment is ready for production.")
        self.memory.remember(owner, "The deployment is not ready for production.")
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory/contradictions", token=self.token_two,
        ))
        self.assertEqual((status, body), (200, {
            "candidates": [], "requires_human_review": True,
        }))


    def test_contradiction_endpoint_requires_authentication_and_get_method(self):
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory/contradictions",
        ))
        self.assertEqual((status, body), (401, {
            "error": "authentication_required",
        }))
        status, body = asyncio.run(self._request(
            "POST", "/v1/memory/contradictions", token=self.token_one,
            payload={},
        ))
        self.assertEqual((status, body), (405, {
            "error": "method_not_allowed",
        }))

    def test_insights_endpoint_is_consent_gated_and_returns_advisory_metadata(self):
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory/insights", token=self.token_one,
        ))
        self.assertEqual((status, body), (200, {
            "findings": [], "requires_human_review": True,
        }))

        status, _ = asyncio.run(self._request(
            "PUT", "/v1/memory/consent", token=self.token_one,
            payload={"enabled": True, "confirm": True},
        ))
        self.assertEqual(status, 200)
        first = self.memory.remember(
            self.auth.resolve_session(self.token_one),
            "The release pipeline uses signed artifacts.",
        )
        second = self.memory.remember(
            self.auth.resolve_session(self.token_one),
            "The release pipeline uses signed artifacts.",
        )
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory/insights", token=self.token_one,
        ))
        self.assertEqual(status, 200)
        self.assertTrue(body["requires_human_review"])
        self.assertEqual(len(body["findings"]), 1)
        finding = body["findings"][0]
        self.assertEqual(finding["kind"], "exact_duplicate")
        self.assertEqual(
            {finding["left_memory_id"], finding["right_memory_id"]},
            {first["id"], second["id"]},
        )
        self.assertNotIn("text", finding)


    def test_unknown_memory_route_returns_not_found(self):
        status, body = asyncio.run(self._request(
            "GET", "/v1/memory/not-a-real-resource", token=self.token_one,
        ))
        self.assertEqual((status, body), (404, {"error": "not_found"}))


if __name__ == "__main__":
    unittest.main()
