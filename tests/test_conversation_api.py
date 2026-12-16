import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path

from api.conversations import YukiConversationAPI
from core.auth import BuiltInAuthService
from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol


class _NoApprovals:
    def authorize_tool(self, name):
        return False


class ConversationAPITests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        root = Path(self.tempdir.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.user = self.auth.bootstrap_admin("admin-user", "a-secure-test-password")
        self.issued = self.auth.authenticate("admin-user", "a-secure-test-password")

        def model(**kwargs):
            return {"text": "Hello from Yuki", "tool_calls": {"tool_calls": []}}

        protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
        loop = AgentExecutionLoop(model, protocol, stream_model=lambda **kwargs: iter([{'type': 'text_delta', 'text': 'Hello '}, {'type': 'text_delta', 'text': 'from Yuki'}]))
        service = ConversationService(ConversationStore(root / "conversations.sqlite"), loop)
        self.app = YukiConversationAPI(self.auth, service)

    def tearDown(self):
        self.tempdir.cleanup()

    def request(self, method, path, payload=None, token=None, query=b""):
        async def run():
            body = json.dumps(payload).encode() if payload is not None else b""
            sent = False
            messages = []
            async def receive():
                nonlocal sent
                if sent:
                    return {"type": "http.disconnect"}
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                messages.append(message)
            headers = []
            if token:
                headers.append((b"authorization", f"Bearer {token}".encode()))
            scope = {
                "type": "http", "method": method, "path": path,
                "headers": headers, "query_string": query,
            }
            await self.app(scope, receive, send)
            status = messages[0]["status"]
            data = json.loads(messages[1]["body"])
            response_headers = dict(messages[0]["headers"])
            return status, data, response_headers
        return asyncio.run(run())

    def test_learning_preference_feedback_requires_auth_and_explicit_consent(self):
        from learning.service import OwnerLearningService

        service = OwnerLearningService(Path(self.tempdir.name) / "learning")
        self.app.learning_service = service
        status, data, _ = self.request(
            "POST", "/v1/learning/preferences",
            {
                "task_type": "coding", "preferred_strategy": "plan_first",
                "rejected_strategy": "direct", "criterion": "accuracy",
                "confirm": True,
            },
        )
        self.assertEqual(status, 401)
        status, data, _ = self.request(
            "POST", "/v1/learning/preferences",
            {
                "task_type": "coding", "preferred_strategy": "plan_first",
                "rejected_strategy": "direct", "criterion": "accuracy",
                "confirm": True,
            }, self.issued.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"], "local_learning_consent_required")
        service.set_consent(
            self.user.user_id, local_learning=True,
            model_training=False, confirm=True,
        )
        status, data, _ = self.request(
            "POST", "/v1/learning/preferences",
            {
                "task_type": "coding", "preferred_strategy": "plan_first",
                "rejected_strategy": "direct", "criterion": "accuracy",
                "confirm": True,
            }, self.issued.token,
        )
        self.assertEqual(status, 201)
        self.assertEqual(data, {"recorded": True})
        status, data, _ = self.request(
            "GET", "/v1/learning/preferences", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["total_comparisons"], 1)
        self.assertFalse(data["contains_conversation_content"])
        self.assertFalse(data["trains_models"])

    def test_learning_preference_feedback_rejects_content_and_invalid_strategy_ids(self):
        from learning.service import OwnerLearningService

        service = OwnerLearningService(Path(self.tempdir.name) / "learning")
        self.app.learning_service = service
        service.set_consent(
            self.user.user_id, local_learning=True,
            model_training=False, confirm=True,
        )
        payload = {
            "task_type": "coding", "preferred_strategy": "plan_first",
            "rejected_strategy": "direct", "criterion": "accuracy",
            "confirm": True,
        }
        payload["prompt"] = "private conversation text"
        status, data, _ = self.request(
            "POST", "/v1/learning/preferences", payload, self.issued.token,
        )
        self.assertEqual(status, 400)
        payload.pop("prompt")
        payload["preferred_strategy"] = "contains spaces and text"
        status, data, _ = self.request(
            "POST", "/v1/learning/preferences", payload, self.issued.token,
        )
        self.assertEqual(status, 400)

    def test_provider_catalog_requires_authentication_and_projects_safe_fields(self):
        self.app.provider_catalog = lambda: [{
            "name": "openai", "label": "OpenAI", "implemented": True,
            "ready": True, "privacy": "cloud_provider",
            "configured_model": "gpt-4.1-mini", "credential_configured": True,
            "selected": True, "status": "api_key_and_model_configured",
            "key_env": "OPENAI_API_KEY", "secret": "must-never-leak",
            "endpoint": "https://private.example",
        }]
        status, data, _ = self.request("GET", "/v1/providers")
        self.assertEqual(status, 401)
        status, data, _ = self.request("GET", "/v1/providers", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["providers"][0]["name"], "openai")
        self.assertTrue(data["providers"][0]["credential_configured"])
        self.assertNotIn("secret", data["providers"][0])
        self.assertNotIn("key_env", data["providers"][0])
        self.assertNotIn("endpoint", data["providers"][0])

    def test_provider_catalog_failure_is_generic(self):
        self.app.provider_catalog = lambda: (_ for _ in ()).throw(RuntimeError("private details"))
        status, data, _ = self.request("GET", "/v1/providers", token=self.issued.token)
        self.assertEqual(status, 500)
        self.assertEqual(data, {"error": "provider_catalog_unavailable"})

    def test_authenticated_identity_endpoint_returns_role(self):
        status, data, _ = self.request("GET", "/v1/auth/me", token=self.issued.token)
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["role"], "admin")
        self.assertEqual(data["user"]["username"], "admin-user")

    def test_provider_selection_requires_admin_and_explicit_scope_confirmation(self):
        calls = []
        self.app.provider_catalog = lambda: [
            {"name": "ollama", "privacy": "local_runtime", "implemented": True, "ready": True}
        ]
        self.app.provider_selector = lambda name: calls.append(name) or {
            "name": name, "label": "Ollama", "selected": True, "ready": True,
            "privacy": "local_runtime",
        }
        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "ollama", "confirm_global": True, "confirm_cloud": False},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["provider"]["name"], "ollama")
        self.assertEqual(calls, ["ollama"])

        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "ollama"}, self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "explicit_confirmation_required")
        self.assertEqual(calls, ["ollama"])

    def test_non_admin_cannot_change_server_wide_provider(self):
        self.app.provider_selector = lambda name: self.fail("selector must not be called")
        self.auth.create_account("regular-user", "a-secure-user-password")
        session = self.auth.authenticate("regular-user", "a-secure-user-password")
        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "ollama", "confirm_global": True, "confirm_cloud": False},
            session.token,
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"], "administrator_required")

    def test_cloud_provider_selection_requires_cloud_consent(self):
        calls = []
        self.app.provider_catalog = lambda: [
            {"name": "openai", "privacy": "cloud_provider", "implemented": True, "ready": True}
        ]
        self.app.provider_selector = lambda name: calls.append(name) or {"name": name}
        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "openai", "confirm_global": True, "confirm_cloud": False},
            self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "cloud_consent_required")
        self.assertEqual(calls, [])

    def test_non_loopback_ollama_endpoint_requires_cloud_consent(self):
        calls = []
        self.app.provider_catalog = lambda: [
            {"name": "ollama", "privacy": "local_or_configured_endpoint",
             "implemented": True, "ready": True}
        ]
        self.app.provider_selector = lambda name: calls.append(name) or {"name": name}
        status, data, _ = self.request(
            "PUT", "/v1/providers/active",
            {"provider": "ollama", "confirm_global": True, "confirm_cloud": False},
            self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "cloud_consent_required")
        self.assertEqual(calls, [])

    def test_login_create_send_history_and_logout(self):
        status, data, headers = self.request(
            "POST", "/v1/auth/login",
            {"username": "admin-user", "password": "a-secure-test-password"},
        )
        self.assertEqual(status, 200)
        token = data["access_token"]
        self.assertEqual(headers[b"cache-control"], b"no-store")

        status, conversation, _ = self.request(
            "POST", "/v1/conversations", {"title": "API test"}, token
        )
        self.assertEqual(status, 201)
        cid = conversation["conversation_id"]

        status, reply, _ = self.request(
            "POST", f"/v1/conversations/{cid}/messages",
            {"content": "Hello", "request_id": "api-request-1", "expected_version": 0},
            token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(reply["answer"], "Hello from Yuki")

        status, history, _ = self.request("GET", f"/v1/conversations/{cid}/messages", token=token)
        self.assertEqual(status, 200)
        self.assertEqual([item["role"] for item in history["messages"]], ["user", "assistant"])

        status, _, _ = self.request("POST", "/v1/auth/logout", token=token)
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", "/v1/conversations", token=token)
        self.assertEqual(status, 401)

    def test_authenticated_request_context_reaches_context_aware_tool(self):
        observed = []

        class AllowPolicy:
            def authorize_tool(self, name):
                return name == "context.echo"

        class ContextHandler:
            def __call__(self, argument):
                return "context-required"
            def invoke_with_context(self, argument, context):
                observed.append((argument, context))
                return "context-ok"

        calls = []
        def model(**kwargs):
            calls.append(True)
            if len(calls) == 1:
                return {"text": "", "tool_calls": {"tool_calls": [
                    {"id": "ctx1", "name": "context.echo", "arguments": {"value": "safe"}}
                ]}}
            return {"text": "finished", "tool_calls": {"tool_calls": []}}

        runtime = GuardedToolRuntime({"context.echo": ContextHandler()}, AllowPolicy(), context_required_tools={"context.echo"})
        loop = AgentExecutionLoop(model, StructuredToolProtocol(runtime))
        service = ConversationService(
            ConversationStore(Path(self.tempdir.name) / "context-conversations.sqlite"), loop
        )
        self.app = YukiConversationAPI(
            self.auth, service,
            tools_for_user=lambda user: [{
                "type": "function",
                "function": {"name": "context.echo", "description": "Context test",
                             "parameters": {"type": "object", "properties": {
                                 "value": {"type": "string"}}, "required": ["value"]}},
            }],
        )
        conversation = service.create(owner_id=self.user.user_id)
        status, result, _ = self.request(
            "POST", f"/v1/conversations/{conversation['conversation_id']}/messages",
            {"content": "Use protected tool", "request_id": "ctx-request-1", "expected_version": 0},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["answer"], "finished")
        self.assertEqual(len(observed), 1)
        argument, context = observed[0]
        self.assertEqual(argument, '{"value":"safe"}')
        self.assertEqual(context.actor_id, self.user.user_id)
        self.assertEqual(context.session_token, self.issued.token)
        self.assertEqual(context.request_id, "ctx-request-1")
        self.assertNotIn(self.issued.token, repr(context))

    def test_unauthenticated_and_forged_owner_fields_are_rejected(self):
        status, _, _ = self.request("GET", "/v1/conversations")
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "POST", "/v1/conversations",
            {"title": "Not allowed", "owner_id": "victim"},
            self.issued.token,
        )
        self.assertEqual(status, 400)

    def test_login_rate_limit_returns_429_and_retry_after(self):
        for _ in range(10):
            status, _, _ = self.request("POST", "/v1/auth/login",
                {"username": "rate-limit-user", "password": "not-the-password"})
            self.assertEqual(status, 401)
        status, data, headers = self.request("POST", "/v1/auth/login",
            {"username": "rate-limit-user", "password": "not-the-password"})
        self.assertEqual(status, 429)
        self.assertEqual(data["error"], "too_many_login_attempts")
        self.assertGreater(int(headers[b"retry-after"]), 0)
    def test_invalid_login_has_generic_error(self):
        status, data, _ = self.request(
            "POST", "/v1/auth/login",
            {"username": "admin-user", "password": "incorrect-password"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(data, {"error": "invalid_credentials"})

    def test_unknown_conversation_does_not_leak_existence(self):
        status, data, _ = self.request(
            "GET", "/v1/conversations/00000000-0000-4000-8000-000000000000/messages",
            token=self.issued.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(data, {"error": "not_found"})

    def test_oversized_body_is_rejected(self):
        async def run():
            events = [
                {"type": "http.request", "body": b"x" * 24_001, "more_body": False}
            ]
            async def receive():
                return events.pop(0)
            sent = []
            async def send(message):
                sent.append(message)
            await self.app(
                {"type": "http", "method": "POST", "path": "/v1/auth/login",
                 "headers": [], "query_string": b""},
                receive, send,
            )
            return sent[0]["status"]
        self.assertEqual(asyncio.run(run()), 400)


    def test_authenticated_stream_endpoint_emits_sse_and_persists_reply(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        async def run():
            body = json.dumps({
                "content": "Stream please", "request_id": "stream-request-1",
                "expected_version": 0,
            }).encode()
            events = [{"type": "http.request", "body": body, "more_body": False}]
            sent = []
            async def receive():
                if events:
                    return events.pop(0)
                await asyncio.Future()
            async def send(message):
                sent.append(message)
            await self.app(
                {"type": "http", "method": "POST",
                 "path": f"/v1/conversations/{cid}/messages/stream",
                 "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                 "query_string": b""},
                receive, send,
            )
            return sent
        sent = asyncio.run(run())
        self.assertEqual(sent[0]["status"], 200)
        headers = dict(sent[0]["headers"])
        self.assertEqual(headers[b"content-type"], b"text/event-stream; charset=utf-8")
        stream = b"".join(item.get("body", b"") for item in sent[1:]).decode()
        self.assertIn("event: delta\n", stream)
        self.assertIn('"text":"Hello "', stream)
        self.assertIn("event: completed\n", stream)
        history = self.app.conversations.history(
            owner_id=self.user.user_id, conversation_id=cid
        )
        self.assertEqual([item["role"] for item in history], ["user", "assistant"])
        self.assertEqual(history[-1]["content"], "Hello from Yuki")


    def test_authenticated_cancel_endpoint_only_cancels_active_owned_generation(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        cancellation = threading.Event()
        key = (self.user.user_id, cid, "cancel-me")
        with self.app._active_lock:
            self.app._active_generations[key] = cancellation
        status, data, _ = self.request(
            "POST", f"/v1/conversations/{cid}/messages/cancel",
            {"request_id": "cancel-me"}, self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"cancel_requested": True})
        self.assertTrue(cancellation.is_set())
        with self.app._active_lock:
            self.app._active_generations.pop(key, None)

    def test_cancel_endpoint_does_not_cancel_another_users_generation(self):
        other = self.app.conversations.create(owner_id="another-owner")
        cid = other["conversation_id"]
        status, data, _ = self.request(
            "POST", f"/v1/conversations/{cid}/messages/cancel",
            {"request_id": "guess"}, self.issued.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(data, {"error": "not_found"})

    def test_memory_clear_requires_auth_and_explicit_confirmation(self):
        class MemoryStub:
            def __init__(self):
                self.owner_ids = []

            def remember(self, user, text, *, category="note"):
                return {}

            def list(self, user, *, limit=50):
                return []

            def forget(self, user, memory_id):
                return False

            def clear(self, user):
                self.owner_ids.append(user.user_id)
                return 3

        memory = MemoryStub()
        self.app.memory_service = memory

        status, data, _ = self.request(
            "DELETE", "/v1/memory", {"confirm": True},
        )
        self.assertEqual(status, 401)

        status, data, _ = self.request(
            "DELETE", "/v1/memory", {}, self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "explicit_confirmation_required"})
        self.assertEqual(memory.owner_ids, [])

        status, data, _ = self.request(
            "DELETE", "/v1/memory", {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"deleted": True, "deleted_count": 3})
        self.assertEqual(memory.owner_ids, [self.user.user_id])

    def test_conversation_delete_requires_auth_confirmation_and_owner_scope(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]

        status, data, _ = self.request("DELETE", f"/v1/conversations/{cid}", {"confirm": True})
        self.assertEqual(status, 401)

        status, data, _ = self.request(
            "DELETE", f"/v1/conversations/{cid}", {}, self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "explicit_confirmation_required"})

        status, data, _ = self.request(
            "DELETE", f"/v1/conversations/{cid}", {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"deleted": True})

        status, data, _ = self.request(
            "GET", f"/v1/conversations/{cid}/messages", token=self.issued.token,
        )
        self.assertEqual(status, 404)

    def test_conversation_delete_is_owner_scoped_and_blocks_active_generation(self):
        other = self.app.conversations.create(owner_id="another-owner")
        other_id = other["conversation_id"]
        status, data, _ = self.request(
            "DELETE", f"/v1/conversations/{other_id}",
            {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 404)

        own = self.app.conversations.create(owner_id=self.user.user_id)
        own_id = own["conversation_id"]
        lease_token = "active-generation-lease"
        self.app.conversations.store.acquire_generation_lease(
            owner_id=self.user.user_id, conversation_id=own_id,
            lease_token=lease_token, ttl_seconds=60,
        )
        status, data, _ = self.request(
            "DELETE", f"/v1/conversations/{own_id}",
            {"confirm": True}, self.issued.token,
        )
        self.assertEqual(status, 409)
        self.assertEqual(data, {"error": "conversation_generation_active"})
        self.app.conversations.store.release_generation_lease(
            owner_id=self.user.user_id, conversation_id=own_id,
            lease_token=lease_token,
        )


if __name__ == "__main__":
    unittest.main()
