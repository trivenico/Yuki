import asyncio
import json
import tempfile
import unittest
from contextlib import contextmanager
from threading import RLock
from pathlib import Path

from api.conversations import YukiConversationAPI
from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService
from core.memory_context import build_memory_context_system_text
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.conversation_service import ConversationService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol


class _FakeKeyringBackend:
    priority = 1


class _FakeKeyringModule:
    def __init__(self):
        self.backend = _FakeKeyringBackend()
        self.values = {}

    def get_keyring(self):
        return self.backend

    def get_password(self, service, account):
        return self.values.get((service, account))

    def set_password(self, service, account, value):
        self.values[(service, account)] = value


class _TestOwnerOperationCoordinator:
    """Deterministic in-process test double; not a distributed production fence."""

    def __init__(self):
        self._locks = {}

    def acquire(self, owner_id, purpose, *, ttl_seconds):
        return (owner_id, purpose)

    @contextmanager
    def protect(self, lease):
        yield

    def release(self, lease):
        return None

    def context_transition_lock(self, owner_id):
        return self._locks.setdefault(owner_id, RLock())

    def begin_context_drain(self, owner_id):
        return owner_id

    def wait_for_context_drain(self, drain, *, timeout_seconds):
        return None

    def reopen_context_gate(self, drain):
        return None

    def acquire_context_use(self, owner_id, *, ttl_seconds):
        return owner_id

    def renew_context_use(self, lease, *, ttl_seconds):
        return lease

    def release_context_use(self, lease):
        return None


class _NoApprovals:
    def authorize_tool(self, name):
        return False


def _loop():
    def model(**kwargs):
        return {"text": "ready", "tool_calls": {"tool_calls": []}}
    return AgentExecutionLoop(model, StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals())))


class MemoryConsentApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.auth = BuiltInAuthService(
            str(self.root / "auth.sqlite"), password_iterations=100_000,
        )
        self.user = self.auth.create_account("memory-user", "long-enough-test-password")
        self.other = self.auth.create_account("other-user", "long-enough-test-password")
        self.token = self.auth.authenticate(
            "memory-user", "long-enough-test-password",
        ).token
        self.other_token = self.auth.authenticate(
            "other-user", "long-enough-test-password",
        ).token
        self.consent = MemoryConsentStore(self.root / "consent.json")
        self.keyring = _FakeKeyringModule()
        self.memory_service = OwnerMemoryService(
            self.root / "owner-memory", self.consent, keyring_module=self.keyring,
            operation_coordinator=_TestOwnerOperationCoordinator(),
        )
        memory_factory = self.memory_service.context_for_owner
        self.store = ConversationStore(str(self.root / "conversations.sqlite"))
        self.service = ConversationService(
            self.store, _loop(), memory_for_owner=memory_factory,
        )
        self.app = YukiConversationAPI(
            self.auth, self.service, memory_consent_store=self.consent,
            memory_service=self.memory_service,
        )

    def tearDown(self):
        self.temp.cleanup()

    def request(self, method, path, token, payload=None):
        body = json.dumps(payload or {}).encode("utf-8")
        events = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            return events.pop(0)

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "method": method, "path": path,
            "headers": [(b"authorization", ("Bearer " + token).encode("ascii"))],
        }
        asyncio.run(self.app(scope, receive, send))
        response = next(item for item in sent if item["type"] == "http.response.body")
        status = next(item["status"] for item in sent if item["type"] == "http.response.start")
        return status, json.loads(response["body"])

    def test_consent_defaults_off_and_is_scoped_to_authenticated_user(self):
        status, payload = self.request("GET", "/v1/memory/consent", self.token)
        self.assertEqual(status, 200)
        self.assertFalse(payload["enabled"])

        status, payload = self.request(
            "PUT", "/v1/memory/consent", self.token,
            {"enabled": True, "confirm": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["enabled"])

        status, payload = self.request("GET", "/v1/memory/consent", self.other_token)
        self.assertEqual(status, 200)
        self.assertFalse(payload["enabled"])

    def test_consent_update_requires_explicit_confirmation_and_boolean(self):
        for payload in (
            {"enabled": True},
            {"enabled": True, "confirm": False},
            {"enabled": "true", "confirm": True},
            {"enabled": 1, "confirm": True},
        ):
            with self.subTest(payload=payload):
                status, response = self.request(
                    "PUT", "/v1/memory/consent", self.token, payload,
                )
                self.assertEqual(status, 400)
                self.assertEqual(response["error"], "explicit_confirmation_required")
        self.assertFalse(self.consent.is_enabled(self.user.user_id))

    def test_memory_crud_is_explicit_and_separate_from_context_consent(self):
        status, payload = self.request("GET", "/v1/memory", self.token)
        self.assertEqual((status, payload), (200, {"memories": []}))
        status, payload = self.request(
            "POST", "/v1/memory", self.token, {"text": "private preference"}
        )
        self.assertEqual((status, payload), (400, {"error": "explicit_confirmation_required"}))
        status, payload = self.request(
            "POST", "/v1/memory", self.token,
            {"text": "x", "owner_id": "other-user", "confirm": True},
        )
        self.assertEqual((status, payload), (400, {"error": "invalid_request"}))

        status, created = self.request(
            "POST", "/v1/memory", self.token,
            {"text": "Prefer local inference", "category": "preference", "confirm": True},
        )
        self.assertEqual(status, 201)
        memory_id = created["memory"]["id"]
        self.assertIsNone(build_memory_context_system_text(
            self.memory_service.context_for_owner(self.user.user_id), "local inference"
        ))
        import hashlib
        owner_key = hashlib.sha256(self.user.user_id.encode("utf-8")).hexdigest()
        encrypted_file = self.root / "owner-memory" / owner_key / "memory.enc.json"
        self.assertTrue(encrypted_file.is_file())
        self.assertNotIn(b"Prefer local inference", encrypted_file.read_bytes())
        self.assertFalse((encrypted_file.parent / "memory.json").exists())

        self.request("PUT", "/v1/memory/consent", self.token, {"enabled": True, "confirm": True})
        context = build_memory_context_system_text(
            self.memory_service.context_for_owner(self.user.user_id), "local inference"
        )
        self.assertIn("Prefer local inference", context)
        status, owner_list = self.request("GET", "/v1/memory", self.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(owner_list["memories"]), 1)
        status, other_list = self.request("GET", "/v1/memory", self.other_token)
        self.assertEqual((status, other_list), (200, {"memories": []}))
        status, other_delete = self.request(
            "DELETE", "/v1/memory/" + memory_id, self.other_token
        )
        self.assertEqual((status, other_delete), (200, {"deleted": False}))

        self.request("PUT", "/v1/memory/consent", self.token, {"enabled": False, "confirm": True})
        status, disabled_list = self.request("GET", "/v1/memory", self.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(disabled_list["memories"]), 1)
        status, deleted = self.request("DELETE", "/v1/memory/" + memory_id, self.token)
        self.assertEqual((status, deleted), (200, {"deleted": True}))

    def test_legacy_plaintext_memory_migrates_only_after_encrypted_verification(self):
        import hashlib
        from companion.memory import MemoryStore

        self.consent.set_enabled(self.user.user_id, True)
        owner_key = hashlib.sha256(self.user.user_id.encode("utf-8")).hexdigest()
        namespace = self.root / "owner-memory" / owner_key
        namespace.mkdir(parents=True, exist_ok=True)
        legacy = MemoryStore(namespace / "memory.json")
        legacy.add("legacy memory item", category="lesson")

        items = self.memory_service.list(self.user)
        self.assertEqual([item["text"] for item in items], ["legacy memory item"])
        self.assertTrue((namespace / "memory.enc.json").is_file())
        self.assertFalse((namespace / "memory.json").exists())
        self.assertNotIn(b"legacy memory item", (namespace / "memory.enc.json").read_bytes())

    def test_global_cli_plaintext_memory_migrates_to_owner_encrypted_store(self):
        import hashlib
        from companion.memory import MemoryStore

        legacy_path = self.root / "yuki_memory.json"
        MemoryStore(legacy_path).add("legacy CLI note", category="lesson")
        service = OwnerMemoryService(
            self.root / "migrated-owner-memory", self.consent,
            keyring_module=self.keyring, legacy_path=legacy_path,
        )
        from core.vector_memory import VectorMemory
        owner_store = service.store_for_owner(self.user.user_id)
        items = owner_store.list()
        self.assertEqual([item["text"] for item in items], ["legacy CLI note"])
        vector_memory = VectorMemory(store=owner_store)
        self.assertEqual(
            vector_memory.search("legacy CLI note")[0]["text"],
            "legacy CLI note",
        )
        self.assertFalse(legacy_path.exists())
        owner_key = hashlib.sha256(self.user.user_id.encode("utf-8")).hexdigest()
        encrypted = self.root / "migrated-owner-memory" / owner_key / "memory.enc.json"
        self.assertTrue(encrypted.is_file())
        self.assertNotIn(b"legacy CLI note", encrypted.read_bytes())

    def test_memory_service_rejects_owner_namespace_symlink(self):
        import hashlib
        import os

        owner_key = hashlib.sha256(self.user.user_id.encode("utf-8")).hexdigest()
        namespace = self.root / "owner-memory" / owner_key
        namespace.parent.mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside-owner"
        outside.mkdir()
        try:
            namespace.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.consent.set_enabled(self.user.user_id, True)
        with self.assertRaisesRegex(RuntimeError, "owner_memory_namespace_unsafe"):
            self.memory_service.remember(self.user, "must not cross owner namespace")

    def test_missing_consent_store_fails_closed(self):
        app = YukiConversationAPI(self.auth, self.service)
        body = b"{}"
        sent = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            sent.append(message)

        asyncio.run(app({
            "type": "http", "method": "GET", "path": "/v1/memory/consent",
            "headers": [(b"authorization", ("Bearer " + self.token).encode("ascii"))],
        }, receive, send))
        self.assertEqual(next(item["status"] for item in sent if item["type"] == "http.response.start"), 503)


if __name__ == "__main__":
    unittest.main()
