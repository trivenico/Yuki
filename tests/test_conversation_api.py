import asyncio
import json
import tempfile
import time
import threading
import unittest
from pathlib import Path

from api.conversations import YukiConversationAPI
from unittest.mock import patch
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
                    await asyncio.Future()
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

    def test_login_rejects_duplicate_json_keys(self):
        async def run():
            body = b'{"username":"attacker","username":"admin-user","password":"a-secure-test-password"}'
            sent = []
            received = False

            async def receive():
                nonlocal received
                if received:
                    return {"type": "http.disconnect"}
                received = True
                return {"type": "http.request", "body": body, "more_body": False}

            async def send(message):
                sent.append(message)

            await self.app(
                {"type": "http", "method": "POST", "path": "/v1/auth/login",
                 "headers": [], "query_string": b""},
                receive, send,
            )
            return sent

        sent = asyncio.run(run())
        self.assertEqual(sent[0]["status"], 400)
        self.assertEqual(json.loads(sent[1]["body"]), {"error": "invalid_request"})

    def test_duplicate_authorization_headers_are_rejected(self):
        async def run(headers):
            sent = []
            received = False

            async def receive():
                nonlocal received
                if received:
                    return {"type": "http.disconnect"}
                received = True
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                sent.append(message)

            await self.app(
                {"type": "http", "method": "GET", "path": "/v1/auth/me",
                 "headers": headers, "query_string": b""},
                receive, send,
            )
            return sent

        token = f"Bearer {self.issued.token}".encode()
        for headers in (
            [(b"authorization", token), (b"authorization", b"Bearer forged")],
            [(b"Authorization", b"Bearer forged"), (b"authorization", token)],
        ):
            sent = asyncio.run(run(headers))
            self.assertEqual(sent[0]["status"], 401)
            self.assertEqual(json.loads(sent[1]["body"]), {"error": "authentication_required"})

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

    def test_unauthenticated_and_forged_owner_fields_are_rejected(self):
        status, _, _ = self.request("GET", "/v1/conversations")
        self.assertEqual(status, 401)
        status, _, _ = self.request(
            "POST", "/v1/conversations",
            {"title": "Not allowed", "owner_id": "victim"},
            self.issued.token,
        )
        self.assertEqual(status, 400)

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

    def test_request_body_read_deadline_returns_408(self):
        from unittest.mock import patch

        async def run():
            sent = []

            async def receive():
                await asyncio.sleep(0.05)
                return {"type": "http.request", "body": b"", "more_body": True}

            async def send(message):
                sent.append(message)

            with patch("api.conversations._BODY_READ_TIMEOUT_SECONDS", 0.01):
                await self.app(
                    {"type": "http", "method": "POST", "path": "/v1/auth/login",
                     "headers": [], "query_string": b""},
                    receive, send,
                )
            return sent

        sent = asyncio.run(run())
        self.assertEqual(sent[0]["status"], 408)
        self.assertEqual(json.loads(sent[1]["body"]), {"error": "request_body_timeout"})

    def test_deeply_nested_json_is_rejected_as_invalid_request(self):
        async def run():
            body = (
                b'{"username":' + b"[" * 1100 + b'0' + b"]" * 1100
                + b',"password":"not-a-password"}'
            )
            sent = []
            received = False

            async def receive():
                nonlocal received
                if received:
                    return {"type": "http.disconnect"}
                received = True
                return {"type": "http.request", "body": body, "more_body": False}

            async def send(message):
                sent.append(message)

            await self.app(
                {"type": "http", "method": "POST", "path": "/v1/auth/login",
                 "headers": [], "query_string": b""},
                receive, send,
            )
            return sent

        sent = asyncio.run(run())
        self.assertEqual(sent[0]["status"], 400)
        self.assertEqual(json.loads(sent[1]["body"]), {"error": "invalid_request"})

    def test_authenticated_request_fails_fast_when_sync_executor_admission_is_full(self):
        acquired = 0
        try:
            while self.app._sync_work_slot.acquire(blocking=False):
                acquired += 1
            self.assertEqual(acquired, 8)
            status, data, _ = self.request(
                "GET", "/v1/auth/me", token=self.issued.token
            )
            self.assertEqual(status, 503)
            self.assertEqual(data, {"error": "server_busy"})
        finally:
            for _ in range(acquired):
                self.app._sync_work_slot.release()

    def test_sync_executor_admission_slot_is_released_after_operation(self):
        result = asyncio.run(self.app._run_sync(lambda value: value, "ok"))
        self.assertEqual(result, "ok")
        self.assertTrue(self.app._sync_work_slot.acquire(blocking=False))
        self.app._sync_work_slot.release()

    def test_cancelled_sync_offload_retains_slot_until_worker_finishes(self):
        started = threading.Event()
        release = threading.Event()

        def blocked_operation():
            started.set()
            release.wait(timeout=2)

        async def run():
            task = asyncio.create_task(self.app._run_sync(blocked_operation))
            for _ in range(100):
                if started.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(started.is_set())
            task.cancel()
            await asyncio.sleep(0.01)
            self.assertFalse(task.done())
            self.assertFalse(self.app._sync_work_slot.acquire(blocking=False))
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(self.app._sync_work_slot.acquire(blocking=False))
            self.app._sync_work_slot.release()

        asyncio.run(run())

    def test_cancelled_generation_retains_admission_until_worker_finishes(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        started = threading.Event()
        release = threading.Event()

        def blocked_reply(**kwargs):
            started.set()
            release.wait(timeout=2)
            return {"status": "completed", "answer": "done"}

        async def run():
            body = json.dumps({
                "content": "Wait", "request_id": "cancelled-generation",
                "expected_version": 0,
            }).encode()
            received = False

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": body, "more_body": False}
                await asyncio.Future()

            async def send(message):
                pass

            with patch.object(self.app.conversations, "reply", side_effect=blocked_reply):
                task = asyncio.create_task(self.app(
                    {"type": "http", "method": "POST",
                     "path": f"/v1/conversations/{cid}/messages",
                     "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                     "query_string": b""},
                    receive, send,
                ))
                for _ in range(100):
                    if started.is_set():
                        break
                    await asyncio.sleep(0.001)
                self.assertTrue(started.is_set())
                task.cancel()
                await asyncio.sleep(0.01)
                self.assertFalse(task.done())
                self.assertFalse(self.app._generation_slot.acquire(blocking=False))
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(self.app._generation_slot.acquire(blocking=False))
                self.app._generation_slot.release()

        asyncio.run(run())

    def test_generation_admission_rejects_work_before_executor_submission(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        self.assertTrue(self.app._generation_slot.acquire(blocking=False))
        try:
            payload = {
                "content": "Please respond", "request_id": "capacity-test",
                "expected_version": 0,
            }
            status, data, _ = self.request(
                "POST", f"/v1/conversations/{cid}/messages", payload, self.issued.token
            )
            self.assertEqual(status, 429)
            self.assertEqual(data, {"error": "generation_capacity_exhausted"})

            status, data, _ = self.request(
                "POST", f"/v1/conversations/{cid}/messages/stream",
                payload, self.issued.token,
            )
            self.assertEqual(status, 429)
            self.assertEqual(data, {"error": "generation_capacity_exhausted"})
        finally:
            self.app._generation_slot.release()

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


    def test_stream_response_start_failure_releases_active_reservation(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]

        async def run():
            body = json.dumps({
                "content": "Disconnect before stream", "request_id": "send-fails",
                "expected_version": 0,
            }).encode()
            received = False

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": body, "more_body": False}
                await asyncio.Future()

            async def send(message):
                if message["type"] == "http.response.start":
                    raise OSError("simulated client disconnect")

            with self.assertRaises(OSError):
                await self.app(
                    {"type": "http", "method": "POST",
                     "path": f"/v1/conversations/{cid}/messages/stream",
                     "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                     "query_string": b""},
                    receive, send,
                )

        asyncio.run(run())
        self.assertEqual(self.app._active_generations, {})
        self.assertTrue(self.app._generation_slot.acquire(blocking=False))
        self.app._generation_slot.release()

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


    def test_stream_receive_failure_signals_generation_cancellation(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        started = threading.Event()
        cancellation_observed = threading.Event()

        def blocking_reply(**kwargs):
            started.set()
            for _ in range(200):
                if kwargs["cancellation_requested"]():
                    cancellation_observed.set()
                    return {"status": "cancelled"}
                time.sleep(0.005)
            return {"status": "completed"}

        async def run():
            body = json.dumps({
                "content": "Stream receive failure", "request_id": "stream-receive-fails",
                "expected_version": 0,
            }).encode()
            received = False
            sent = []

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": body, "more_body": False}
                raise OSError("simulated streaming receive failure")

            async def send(message):
                sent.append(message)

            with patch.object(self.app.conversations, "reply", side_effect=blocking_reply):
                await asyncio.wait_for(self.app(
                    {"type": "http", "method": "POST",
                     "path": f"/v1/conversations/{cid}/messages/stream",
                     "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                     "query_string": b""},
                    receive, send,
                ), timeout=2.0)
            return sent

        sent = asyncio.run(run())
        self.assertTrue(cancellation_observed.is_set())
        stream = b"".join(message.get("body", b"") for message in sent).decode()
        self.assertIn("event: cancelled", stream)
        self.assertEqual(self.app._active_generations, {})
        self.assertTrue(self.app._generation_slot.acquire(blocking=False))
        self.app._generation_slot.release()

    def test_stream_send_failure_does_not_leak_blocked_sentinel_task(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        original_queue = asyncio.Queue

        def produce_many_deltas(**kwargs):
            for index in range(100):
                kwargs["on_text_delta"](f"delta-{index}")
            return {"status": "completed"}

        async def run():
            body = json.dumps({
                "content": "Disconnect during stream", "request_id": "send-body-fails",
                "expected_version": 0,
            }).encode()
            received = [{"type": "http.request", "body": body, "more_body": False}]

            async def receive():
                if received:
                    return received.pop(0)
                await asyncio.Future()

            async def send(message):
                if message["type"] == "http.response.body" and message.get("more_body"):
                    raise OSError("simulated disconnect during SSE")

            with patch.object(asyncio, "Queue", side_effect=lambda maxsize=0: original_queue(maxsize=1)):
                with patch.object(self.app.conversations, "reply", side_effect=produce_many_deltas):
                    with self.assertRaises(OSError):
                        await asyncio.wait_for(self.app(
                            {"type": "http", "method": "POST",
                             "path": f"/v1/conversations/{cid}/messages/stream",
                             "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                             "query_string": b""},
                            receive, send,
                        ), timeout=2.0)

        asyncio.run(run())
        self.assertEqual(self.app._active_generations, {})
        self.assertTrue(self.app._generation_slot.acquire(blocking=False))
        self.app._generation_slot.release()

    def test_stream_completion_is_not_lost_when_event_queue_is_full(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        original_queue = asyncio.Queue

        def produce_many_deltas(**kwargs):
            for index in range(100):
                kwargs["on_text_delta"](f"delta-{index}")
            return {"status": "completed"}

        async def run():
            body = json.dumps({
                "content": "Queue saturation", "request_id": "stream-queue-full",
                "expected_version": 0,
            }).encode()
            received = [{"type": "http.request", "body": body, "more_body": False}]
            sent = []

            async def receive():
                if received:
                    return received.pop(0)
                await asyncio.Future()

            async def send(message):
                sent.append(message)
                if message["type"] == "http.response.body":
                    await asyncio.sleep(0.01)

            with patch.object(asyncio, "Queue", side_effect=lambda maxsize=0: original_queue(maxsize=1)):
                with patch.object(self.app.conversations, "reply", side_effect=produce_many_deltas):
                    await asyncio.wait_for(self.app(
                        {"type": "http", "method": "POST",
                         "path": f"/v1/conversations/{cid}/messages/stream",
                         "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                         "query_string": b""},
                        receive, send,
                    ), timeout=2.0)
            return sent

        sent = asyncio.run(run())
        self.assertEqual(sent[0]["status"], 200)
        stream = b"".join(item.get("body", b"") for item in sent[1:]).decode()
        self.assertIn("stream_consumer_too_slow", stream)


    def test_non_streaming_worker_task_creation_failure_releases_admission(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]

        async def run():
            body = json.dumps({
                "content": "Task setup failure", "request_id": "task-setup-fails",
                "expected_version": 0,
            }).encode()
            received = False
            sent = []

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": body, "more_body": False}
                await asyncio.Future()

            async def send(message):
                sent.append(message)

            original_create_task = asyncio.create_task
            failed = False

            def fail_first_task(coro, *args, **kwargs):
                nonlocal failed
                if not failed:
                    failed = True
                    close = getattr(coro, "close", None)
                    if callable(close):
                        close()
                    raise RuntimeError("simulated task scheduling failure")
                return original_create_task(coro, *args, **kwargs)

            request = original_create_task(self.app(
                {"type": "http", "method": "POST",
                 "path": f"/v1/conversations/{cid}/messages",
                 "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                 "query_string": b""},
                receive, send,
            ))
            with patch("api.conversations.asyncio.create_task", side_effect=fail_first_task):
                await asyncio.wait_for(request, timeout=2.0)
            return sent

        sent = asyncio.run(run())
        self.assertTrue(sent)
        self.assertEqual(sent[0]["status"], 500)
        self.assertEqual(self.app._active_generations, {})
        self.assertTrue(self.app._generation_slot.acquire(blocking=False))
        self.app._generation_slot.release()

    def test_non_streaming_disconnect_signals_generation_cancellation(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        started = threading.Event()
        cancellation_observed = threading.Event()
        disconnected = asyncio.Event()

        def blocking_reply(**kwargs):
            started.set()
            for _ in range(200):
                if kwargs["cancellation_requested"]():
                    cancellation_observed.set()
                    return {"status": "cancelled"}
                time.sleep(0.005)
            return {"status": "completed"}

        async def run():
            body = json.dumps({
                "content": "Cancel after disconnect", "request_id": "disconnect-nonstream",
                "expected_version": 0,
            }).encode()
            received = False
            sent = []

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": body, "more_body": False}
                await disconnected.wait()
                return {"type": "http.disconnect"}

            async def send(message):
                sent.append(message)

            with patch.object(self.app.conversations, "reply", side_effect=blocking_reply):
                request = asyncio.create_task(self.app(
                    {"type": "http", "method": "POST",
                     "path": f"/v1/conversations/{cid}/messages",
                     "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                     "query_string": b""},
                    receive, send,
                ))
                self.assertTrue(await asyncio.to_thread(started.wait, 1.0))
                disconnected.set()
                await asyncio.wait_for(request, timeout=2.0)
            return sent

        sent = asyncio.run(run())
        self.assertTrue(cancellation_observed.is_set())
        self.assertEqual(sent, [])
        self.assertEqual(self.app._active_generations, {})
        self.assertTrue(self.app._generation_slot.acquire(blocking=False))
        self.app._generation_slot.release()

    def test_non_streaming_receive_failure_still_cleans_generation_state(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        started = threading.Event()
        cancellation_observed = threading.Event()

        def blocking_reply(**kwargs):
            started.set()
            for _ in range(200):
                if kwargs["cancellation_requested"]():
                    cancellation_observed.set()
                    return {"status": "cancelled"}
                time.sleep(0.005)
            return {"status": "completed"}

        async def run():
            body = json.dumps({
                "content": "Receive failure", "request_id": "receive-fails",
                "expected_version": 0,
            }).encode()
            received = False
            sent = []

            async def receive():
                nonlocal received
                if not received:
                    received = True
                    return {"type": "http.request", "body": body, "more_body": False}
                raise OSError("simulated ASGI receive failure")

            async def send(message):
                sent.append(message)

            with patch.object(self.app.conversations, "reply", side_effect=blocking_reply):
                request = asyncio.create_task(self.app(
                    {"type": "http", "method": "POST",
                     "path": f"/v1/conversations/{cid}/messages",
                     "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                     "query_string": b""},
                    receive, send,
                ))
                self.assertTrue(await asyncio.to_thread(started.wait, 1.0))
                await asyncio.wait_for(request, timeout=2.0)
            return sent

        sent = asyncio.run(run())
        self.assertTrue(cancellation_observed.is_set())
        self.assertEqual(sent, [])
        self.assertEqual(self.app._active_generations, {})
        self.assertTrue(self.app._generation_slot.acquire(blocking=False))
        self.app._generation_slot.release()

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

if __name__ == "__main__":
    unittest.main()
