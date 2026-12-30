"""Regression tests for authenticated, owner-scoped memory consent and CRUD."""
import asyncio
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

from api.memory import AuthenticatedMemoryAPI
from companion.memory import MemoryConsentStore
from core.auth import BuiltInAuthService
from core.owner_memory_service import OwnerMemoryService
from core.owner_erasure_fence import OwnerErasureFence


class _App:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


class AuthenticatedMemoryAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.auth = BuiltInAuthService(
            str(self.root / "auth.sqlite3"), password_iterations=100_000,
        )
        self.owner = self.auth.create_account("memory-owner", "long-enough-test-password")
        self.other = self.auth.create_account("memory-other", "long-enough-test-password")
        self.owner_token = self.auth.authenticate(
            "memory-owner", "long-enough-test-password",
        ).token
        self.other_token = self.auth.authenticate(
            "memory-other", "long-enough-test-password",
        ).token
        self.consent = MemoryConsentStore(self.root / "consent.json")
        self.erasure_fence = OwnerErasureFence(self.root / "owner-erasure.sqlite3")
        self.memory = OwnerMemoryService(
            self.root / "owner-memory", self.consent,
            erasure_fence=self.erasure_fence,
        )
        self.api = AuthenticatedMemoryAPI(_App(), self.auth, self.memory)

    def request(self, method, path, token, payload=None):
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        events = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            return events.pop(0)

        async def send(message):
            sent.append(message)

        asyncio.run(self.api({
            "type": "http", "method": method, "path": path,
            "headers": [(b"authorization", ("Bearer " + token).encode("ascii"))],
        }, receive, send))
        start = next(item for item in sent if item["type"] == "http.response.start")
        response = next(item for item in sent if item["type"] == "http.response.body")
        return start["status"], json.loads(response["body"] or b"{}")

    def test_consent_defaults_off_and_is_scoped_to_authenticated_owner(self):
        self.assertEqual(self.request("GET", "/v1/memory/consent", self.owner_token),
                         (200, {"enabled": False}))
        self.assertEqual(self.request(
            "PUT", "/v1/memory/consent", self.owner_token,
            {"enabled": True, "confirm": True},
        ), (200, {"enabled": True}))
        self.assertEqual(self.request("GET", "/v1/memory/consent", self.other_token),
                         (200, {"enabled": False}))

    def test_erasure_tombstone_returns_gone_and_cleanup_stays_available(self):
        self.assertEqual(self.request(
            "PUT", "/v1/memory/consent", self.owner_token,
            {"enabled": True, "confirm": True},
        ), (200, {"enabled": True}))
        self.assertEqual(self.request(
            "POST", "/v1/memory", self.owner_token,
            {"text": "private memory", "category": "note"},
        )[0], 201)
        self.erasure_fence.create_tombstone(
            owner_id=self.owner.user_id, request_id="api-erasure-request",
        )
        self.assertEqual(self.request(
            "GET", "/v1/memory", self.owner_token,
        ), (410, {"error": "account_erasure_in_progress"}))
        self.assertEqual(self.request(
            "POST", "/v1/memory", self.owner_token,
            {"text": "must not persist", "category": "note"},
        ), (410, {"error": "account_erasure_in_progress"}))
        self.assertEqual(self.request(
            "GET", "/v1/memory/consent", self.owner_token,
        ), (410, {"error": "account_erasure_in_progress"}))
        self.assertEqual(self.request(
            "PUT", "/v1/memory/consent", self.owner_token,
            {"enabled": True, "confirm": True},
        ), (410, {"error": "account_erasure_in_progress"}))
        self.assertEqual(self.request(
            "DELETE", "/v1/memory", self.owner_token, {"confirm": True},
        ), (200, {"deleted": 1}))

    def test_consent_update_requires_explicit_confirmation_and_boolean(self):
        invalid = (
            {"enabled": True},
            {"enabled": True, "confirm": False},
            {"enabled": "true", "confirm": True},
            {"enabled": 1, "confirm": True},
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                status, response = self.request(
                    "PUT", "/v1/memory/consent", self.owner_token, payload,
                )
                self.assertEqual(status, 400)
                self.assertEqual(response["error"], "explicit_consent_confirmation_required")
        self.assertFalse(self.consent.is_enabled(self.owner.user_id))

    def test_memory_crud_requires_consent_and_never_crosses_owner_boundary(self):
        self.assertEqual(self.request("GET", "/v1/memory", self.owner_token),
                         (200, {"memories": []}))
        self.assertEqual(self.request(
            "POST", "/v1/memory", self.owner_token,
            {"text": "private preference", "category": "preference"},
        ), (403, {"error": "memory_consent_required"}))

        self.assertEqual(self.request(
            "PUT", "/v1/memory/consent", self.owner_token,
            {"enabled": True, "confirm": True},
        ), (200, {"enabled": True}))
        status, created = self.request(
            "POST", "/v1/memory", self.owner_token,
            {"text": "Prefer local inference", "category": "preference"},
        )
        self.assertEqual(status, 201)
        memory_id = created["memory"]["id"]
        self.assertEqual(len(self.request("GET", "/v1/memory", self.owner_token)[1]["memories"]), 1)
        self.assertEqual(self.request("GET", "/v1/memory", self.other_token),
                         (200, {"memories": []}))
        self.assertEqual(self.request(
            "DELETE", "/v1/memory/" + memory_id, self.other_token,
        ), (404, {"deleted": False}))

        self.assertEqual(self.request(
            "PUT", "/v1/memory/consent", self.owner_token,
            {"enabled": False, "confirm": True},
        ), (200, {"enabled": False}))
        self.assertEqual(self.request("GET", "/v1/memory", self.owner_token),
                         (200, {"memories": []}))
        self.assertEqual(self.request(
            "DELETE", "/v1/memory/" + memory_id, self.owner_token,
        ), (200, {"deleted": True}))

    def test_full_erase_requires_confirmation_and_revokes_consent(self):
        self.request("PUT", "/v1/memory/consent", self.owner_token,
                     {"enabled": True, "confirm": True})
        self.request("POST", "/v1/memory", self.owner_token,
                     {"text": "erase me", "category": "note"})
        self.assertEqual(self.request("DELETE", "/v1/memory", self.owner_token),
                         (400, {"error": "explicit_erase_confirmation_required"}))
        status, result = self.request(
            "DELETE", "/v1/memory", self.owner_token, {"confirm": True},
        )
        self.assertEqual(status, 200)
        self.assertGreaterEqual(result["deleted"], 1)
        self.assertFalse(self.consent.is_enabled(self.owner.user_id))
        self.assertEqual(self.request("GET", "/v1/memory", self.owner_token),
                         (200, {"memories": []}))

    def test_owner_memory_store_rejects_symlink_and_hardlink_memory_files(self):
        self.consent.set_enabled(self.owner.user_id, True)
        namespace = self.root / "owner-memory" / hashlib.sha256(
            self.owner.user_id.encode("utf-8")
        ).hexdigest()
        namespace.mkdir(parents=True, exist_ok=True, mode=0o700)
        target = self.root / "outside-memory.json"
        target.write_text("[]", encoding="utf-8")
        memory_file = namespace / "memory.json"
        try:
            memory_file.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaisesRegex(RuntimeError, "owner_memory_file_unsafe"):
            self.memory.remember(self.owner, "must not follow symlink")
        memory_file.unlink()
        try:
            os.link(target, memory_file)
        except (OSError, NotImplementedError):
            self.skipTest("hard links unavailable")
        with self.assertRaisesRegex(RuntimeError, "owner_memory_file_unsafe"):
            self.memory.remember(self.owner, "must not follow hard link")
        self.assertEqual(target.read_text(encoding="utf-8"), "[]")


if __name__ == "__main__":
    unittest.main()
