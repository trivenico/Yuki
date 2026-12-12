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
        self.native_stream_calls = []

        def native_stream(**kwargs):
            self.native_stream_calls.append(kwargs)
            return iter([
                {"type": "text_delta", "text": "UNVERIFIED PROVIDER FRAGMENT"},
            ])

        loop = AgentExecutionLoop(model, protocol, stream_model=native_stream)
        service = ConversationService(ConversationStore(root / "conversations.sqlite"), loop)
        self.app = YukiConversationAPI(self.auth, service)

    def tearDown(self):
        self.tempdir.cleanup()

    def request(self, method, path, payload=None, token=None, query=b""):
        async def run():
            body = (payload if isinstance(payload, bytes) else json.dumps(payload).encode()) if payload is not None else b""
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

    def test_unresolved_memory_receipts_are_owner_scoped_and_review_only(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        request_id = "review-memory-receipt"
        lease_token = "review-memory-lease"
        store = self.app.conversations.store
        store.append_message(
            owner_id=self.user.user_id, conversation_id=cid,
            role="user", content="Remember this safely",
            idempotency_key=request_id, expected_version=0,
            generation_request_id=request_id,
        )
        store.acquire_generation_lease(
            owner_id=self.user.user_id, conversation_id=cid,
            lease_token=lease_token, ttl_seconds=30,
        )
        store.begin_memory_operation(
            owner_id=self.user.user_id, conversation_id=cid,
            request_id=request_id, operation="remember",
            fingerprint="d" * 64, lease_token=lease_token,
        )
        store.release_generation_lease(
            owner_id=self.user.user_id, conversation_id=cid,
            lease_token=lease_token,
        )
        unknown_request_id = "review-unknown-receipt"
        store.append_message(
            owner_id=self.user.user_id, conversation_id=cid,
            role="user", content="Correct this detail",
            idempotency_key=unknown_request_id, expected_version=1,
            generation_request_id=unknown_request_id,
        )
        unknown_lease = "review-unknown-lease"
        store.acquire_generation_lease(
            owner_id=self.user.user_id, conversation_id=cid,
            lease_token=unknown_lease, ttl_seconds=30,
        )
        store.begin_memory_operation(
            owner_id=self.user.user_id, conversation_id=cid,
            request_id=unknown_request_id, operation="correct",
            fingerprint="f" * 64, lease_token=unknown_lease,
        )
        store.finish_memory_operation(
            owner_id=self.user.user_id, conversation_id=cid,
            request_id=unknown_request_id, status="unknown",
            result=None, lease_token=unknown_lease,
        )
        store.release_generation_lease(
            owner_id=self.user.user_id, conversation_id=cid,
            lease_token=unknown_lease,
        )

        status, data, _ = self.request(
            "GET", f"/v1/conversations/{cid}/memory-operations",
            token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["review_only"])
        self.assertEqual(
            {(item["request_id"], item["operation"], item["status"])
             for item in data["operations"]},
            {
                (request_id, "remember", "started"),
                (unknown_request_id, "correct", "unknown"),
            },
        )
        self.assertTrue(all(
            set(item) == {"request_id", "operation", "status", "created_at", "updated_at"}
            for item in data["operations"]
        ))

        other = store.create_conversation(owner_id="another-owner")
        status, data, _ = self.request(
            "GET", f"/v1/conversations/{other['conversation_id']}/memory-operations",
            token=self.issued.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(data, {"error": "not_found"})

    def test_conversation_tool_recovery_review_is_owner_scoped_and_read_only(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        request_id = "tool-recovery-review-request"
        store = self.app.conversations.store
        store.append_message(
            owner_id=self.user.user_id, conversation_id=cid, role="user",
            content="Run the approved action", idempotency_key=request_id,
            expected_version=0, generation_request_id=request_id,
        )
        checkpoint = {"phase": "model_running", "tool_recovery": {
            "state": "operator_review_required", "call_count": 2,
            "completed_count": 1, "recoverable_result_count": 1,
            "prepared_count": 0, "claimed_count": 0,
            "started_count": 1, "unknown_count": 0,
            "automatic_replay": False,
        }}
        store.update_generation_checkpoint(
            owner_id=self.user.user_id, conversation_id=cid,
            request_id=request_id, checkpoint=checkpoint,
        )
        store.finish_generation(
            owner_id=self.user.user_id, conversation_id=cid,
            request_id=request_id, status="interrupted",
        )
        status, data, _ = self.request(
            "GET", f"/v1/conversations/{cid}/tool-operations",
            token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["review_only"])
        self.assertEqual(data["operations"][0]["state"], "operator_review_required")
        self.assertEqual(data["operations"][0]["counts"]["started_count"], 1)
        self.assertFalse(data["operations"][0]["automatic_replay"])
        self.assertNotIn("execution_id", data["operations"][0])
        other = store.create_conversation(owner_id="another-owner")
        status, data, _ = self.request(
            "GET", f"/v1/conversations/{other['conversation_id']}/tool-operations",
            token=self.issued.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(data, {"error": "not_found"})
    def test_unresolved_memory_receipt_review_validates_limit(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        status, data, _ = self.request(
            "GET", f"/v1/conversations/{cid}/memory-operations",
            token=self.issued.token, query=b"limit=101",
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "invalid_pagination"})

    def test_history_endpoint_includes_durable_memory_operation_status(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        request_id = "api-memory-history"
        lease_token = "api-memory-lease"
        user = self.app.conversations.store.append_message(
            owner_id=self.user.user_id, conversation_id=cid,
            role="user", content="Remember this detail",
            idempotency_key=request_id, expected_version=0,
            generation_request_id=request_id,
        )
        store = self.app.conversations.store
        store.acquire_generation_lease(
            owner_id=self.user.user_id, conversation_id=cid,
            lease_token=lease_token, ttl_seconds=30,
        )
        store.begin_memory_operation(
            owner_id=self.user.user_id, conversation_id=cid,
            request_id=request_id, operation="remember",
            fingerprint="c" * 64, lease_token=lease_token,
        )
        store.finish_memory_operation(
            owner_id=self.user.user_id, conversation_id=cid,
            request_id=request_id, status="completed",
            result={"changed": True}, lease_token=lease_token,
        )
        store.append_message(
            owner_id=self.user.user_id, conversation_id=cid,
            role="assistant", content="Saved that detail.",
            idempotency_key="assistant:" + request_id,
            expected_version=user["version"], lease_token=lease_token,
        )
        store.release_generation_lease(
            owner_id=self.user.user_id, conversation_id=cid,
            lease_token=lease_token,
        )
        status, data, _ = self.request(
            "GET", f"/v1/conversations/{cid}/messages", token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertNotIn("memory_status", data["messages"][0])
        self.assertEqual(data["messages"][1]["memory_status"], "saved")

    def test_approval_preview_and_resolution_are_authenticated_and_owner_scoped(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        observed = {}

        def preview(*, owner_id, conversation_id, pending_id):
            observed["preview"] = (owner_id, conversation_id, pending_id)
            return {"pending_id": pending_id, "action": {"tool_name": "safe_read"},
                    "action_digest": "a" * 64, "status": "pending"}

        def resolve(*, owner_id, conversation_id, pending_id, action_digest, decision):
            observed["resolve"] = (owner_id, conversation_id, pending_id, action_digest, decision)
            return {"pending_id": pending_id, "status": "approval_denied", "approved": False, "result": {"private": "must-not-leak"}}

        self.app.conversations.preview_approval = preview
        self.app.conversations.resolve_approval = resolve
        pending_id = "p" * 32

        status, data, _ = self.request(
            "GET", f"/v1/conversations/{cid}/approvals/{pending_id}",
            token=self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["action"]["tool_name"], "safe_read")
        self.assertEqual(observed["preview"], (self.user.user_id, cid, pending_id))

        status, data, _ = self.request(
            "POST", f"/v1/conversations/{cid}/approvals/{pending_id}",
            {"action_digest": "a" * 64, "decision": "deny"},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "approval_denied")
        self.assertNotIn("result", data)
        self.assertEqual(
            observed["resolve"],
            (self.user.user_id, cid, pending_id, "a" * 64, "deny"),
        )

    def test_approval_endpoints_reject_unauthenticated_and_extra_decision_fields(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        pending_id = "p" * 32
        path = f"/v1/conversations/{cid}/approvals/{pending_id}"

        status, data, _ = self.request("GET", path)
        self.assertEqual(status, 401)
        self.assertEqual(data, {"error": "authentication_required"})

        status, data, _ = self.request(
            "POST", path,
            {"action_digest": "a" * 64, "decision": "approve", "tool_name": "forged"},
            self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "invalid_request"})

    def test_approval_endpoint_rejects_duplicate_json_keys(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        status, data, _ = self.request(
            "POST",
            f"/v1/conversations/{cid}/approvals/{'p' * 32}",
            b'{"action_digest":"' + (b"a" * 64) +
            b'","action_digest":"' + (b"b" * 64) +
            b'","decision":"approve"}',
            self.issued.token,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data, {"error": "invalid_request"})

    def test_approval_endpoint_does_not_accept_malformed_pending_ids(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        status, data, _ = self.request(
            "GET", f"/v1/conversations/{cid}/approvals/not-valid",
            token=self.issued.token,
        )
        self.assertEqual(status, 404)
        self.assertEqual(data, {"error": "not_found"})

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
        self.assertNotIn("event: delta\n", stream)
        self.assertNotIn("UNVERIFIED PROVIDER FRAGMENT", stream)
        self.assertEqual(self.native_stream_calls, [])
        self.assertIn("event: completed\n", stream)
        completed_frame = next(
            frame for frame in stream.split("\\n\\n")
            if frame.startswith("event: completed\\n")
        )
        completed_payload = json.loads(
            next(line[6:] for line in completed_frame.splitlines() if line.startswith("data: "))
        )
        self.assertIn("verification", completed_payload["result"])
        self.assertEqual(completed_payload["result"]["answer"], "Hello from Yuki")
        self.assertEqual(
            completed_payload["result"]["verification"]["semantic_entailment"],
            "not_proven",
        )
        history = self.app.conversations.history(
            owner_id=self.user.user_id, conversation_id=cid
        )
        self.assertEqual([item["role"] for item in history], ["user", "assistant"])
        self.assertEqual(history[-1]["content"], "Hello from Yuki")


    def test_history_endpoint_maps_answer_provenance_corruption_to_server_error(self):
        import sqlite3
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        self.app.conversations.reply(
            owner_id=self.user.user_id, conversation_id=cid,
            user_text="Hello", request_id="history-integrity-check",
            expected_version=0, tools=[],
        )
        assistant = self.app.conversations.history(
            owner_id=self.user.user_id, conversation_id=cid,
        )[-1]
        store = self.app.conversations.store
        with sqlite3.connect(store.database_path) as db:
            db.execute(
                "UPDATE conversation_messages SET content=? WHERE message_id=?",
                ("Tampered", assistant["message_id"]),
            )
        status, data, _ = self.request(
            "GET", f"/v1/conversations/{cid}/messages", token=self.issued.token,
        )
        self.assertEqual(status, 500)
        self.assertEqual(data, {"error": "conversation_integrity_failure"})

    def test_authenticated_tool_definitions_are_snapshotted_per_request(self):
        configured = [{
            "type": "function",
            "function": {"name": "safe_lookup", "parameters": {"properties": {"q": {"type": "string"}}}},
        }]
        original_factory = self.app.tools_for_user
        self.app.tools_for_user = lambda _user: configured
        try:
            snapshot = self.app._snapshot_tools(self.user)
        finally:
            self.app.tools_for_user = original_factory
        configured[0]["function"]["name"] = "privileged_lookup"
        configured[0]["function"]["parameters"]["properties"]["q"]["type"] = "object"
        self.assertEqual(snapshot[0]["function"]["name"], "safe_lookup")
        self.assertEqual(snapshot[0]["function"]["parameters"]["properties"]["q"]["type"], "string")

    def test_sse_reports_failed_generation_as_failed_not_completed(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        original_reply = self.app.conversations.reply
        self.app.conversations.reply = lambda **_kwargs: {
            "status": "failed", "answer": "The request could not be completed.",
            "verification": {"reason": "generation_failed"}, "version": 1,
        }

        async def run():
            body = json.dumps({
                "content": "Please answer", "request_id": "failed-sse-1",
                "expected_version": 0,
            }).encode()
            incoming = [{"type": "http.request", "body": body, "more_body": False}]
            sent = []

            async def receive():
                if incoming:
                    return incoming.pop(0)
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

        try:
            sent = asyncio.run(run())
        finally:
            self.app.conversations.reply = original_reply

        stream = b"".join(item.get("body", b"") for item in sent[1:]).decode()
        self.assertIn("event: failed\\n", stream)
        self.assertNotIn("event: completed\\n", stream)
        frame = next(frame for frame in stream.split("\\n\\n") if frame.startswith("event: failed\\n"))
        payload = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
        self.assertEqual(payload["result"]["status"], "failed")

    def test_sse_releases_answer_and_verification_only_as_one_terminal_result(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        observed = {}
        original_reply = self.app.conversations.reply

        def reply(**kwargs):
            observed.update(kwargs)
            return {
                "status": "completed", "answer": "Atomic verified answer",
                "verification": {
                    "schema": "yuki.verification-provenance.v1",
                    "citation_integrity": "passed",
                    "independent_verifier": "accepted",
                    "semantic_entailment": "not_proven",
                    "reason": "independent_verifier_accepted",
                },
                "version": 1,
            }

        self.app.conversations.reply = reply

        async def run():
            body = json.dumps({
                "content": "Please answer", "request_id": "atomic-sse-1",
                "expected_version": 0,
            }).encode()
            incoming = [{"type": "http.request", "body": body, "more_body": False}]
            sent = []

            async def receive():
                if incoming:
                    return incoming.pop(0)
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

        try:
            sent = asyncio.run(run())
        finally:
            self.app.conversations.reply = original_reply

        stream = b"".join(item.get("body", b"") for item in sent[1:]).decode()
        self.assertNotIn("event: delta\\n", stream)
        self.assertNotIn("on_text_delta", observed)
        frame = next(frame for frame in stream.split("\\n\\n") if frame.startswith("event: completed\\n"))
        payload = json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))
        self.assertEqual(payload["result"]["answer"], "Atomic verified answer")
        self.assertEqual(payload["result"]["verification"]["citation_integrity"], "passed")

    def test_client_disconnect_requests_cooperative_cancellation_and_cleans_active_generation(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        observed = {"cancelled": False}
        started = threading.Event()
        disconnected = threading.Event()
        original_reply = self.app.conversations.reply

        def blocking_reply(*, owner_id, conversation_id, user_text, request_id,
                           expected_version, tools, task_result_id=None,
                           on_text_delta, cancellation_requested):
            deadline = threading.Event()
            while not cancellation_requested():
                if deadline.wait(0.01):
                    break
            observed["cancelled"] = cancellation_requested()
            return {"status": "cancelled", "version": 1}

        self.app.conversations.reply = blocking_reply

        async def run():
            body = json.dumps({
                "content": "Disconnect please", "request_id": "disconnect-request-1",
                "expected_version": 0,
            }).encode()
            sent = []
            received_request = False

            async def receive():
                nonlocal received_request
                if not received_request:
                    received_request = True
                    return {"type": "http.request", "body": body, "more_body": False}
                await asyncio.to_thread(started.wait)
                disconnected.set()
                return {"type": "http.disconnect"}

            async def send(message):
                sent.append(message)
                if message.get("type") == "http.response.start":
                    started.set()
                elif message.get("type") == "http.response.body" and disconnected.is_set():
                    raise RuntimeError("client disconnected")

            try:
                await self.app(
                    {"type": "http", "method": "POST",
                     "path": f"/v1/conversations/{cid}/messages/stream",
                     "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                     "query_string": b""},
                    receive, send,
                )
            except RuntimeError as exc:
                self.assertEqual(str(exc), "client disconnected")
            else:
                self.fail("disconnected response transport should abort the stream")

        try:
            asyncio.run(run())
        finally:
            self.app.conversations.reply = original_reply

        self.assertTrue(observed["cancelled"])
        self.assertNotIn((self.user.user_id, cid, "disconnect-request-1"),
                         self.app._active_generations)

    def test_asgi_request_task_cancellation_waits_for_generation_worker_cleanup(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        cancellation_observed = threading.Event()
        release_worker = threading.Event()
        worker_finished = threading.Event()
        original_reply = self.app.conversations.reply

        def blocking_reply(*, owner_id, conversation_id, user_text, request_id,
                           expected_version, tools, task_result_id=None,
                           on_text_delta, cancellation_requested):
            while not cancellation_requested():
                threading.Event().wait(0.01)
            cancellation_observed.set()
            release_worker.wait(2.0)
            worker_finished.set()
            return {"status": "cancelled", "version": 1}

        self.app.conversations.reply = blocking_reply

        async def run():
            body = json.dumps({
                "content": "Cancel request task", "request_id": "asgi-task-cancel-1",
                "expected_version": 0,
            }).encode()
            sent = []
            received_request = False

            async def receive():
                nonlocal received_request
                if not received_request:
                    received_request = True
                    return {"type": "http.request", "body": body, "more_body": False}
                await asyncio.Future()

            async def send(message):
                sent.append(message)

            request_task = asyncio.create_task(self.app(
                {"type": "http", "method": "POST",
                 "path": f"/v1/conversations/{cid}/messages/stream",
                 "headers": [(b"authorization", f"Bearer {self.issued.token}".encode())],
                 "query_string": b""},
                receive, send,
            ))
            while not sent:
                await asyncio.sleep(0)
            request_task.cancel()
            await asyncio.wait_for(asyncio.to_thread(cancellation_observed.wait), timeout=2.0)
            self.assertFalse(request_task.done(), "request returned before its worker finished")
            release_worker.set()
            try:
                await request_task
            except asyncio.CancelledError:
                pass
            self.assertTrue(worker_finished.is_set())

        try:
            asyncio.run(run())
        finally:
            release_worker.set()
            self.app.conversations.reply = original_reply

        self.assertTrue(cancellation_observed.is_set())
        self.assertTrue(worker_finished.is_set())
        self.assertNotIn((self.user.user_id, cid, "asgi-task-cancel-1"),
                         self.app._active_generations)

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

    def test_message_endpoint_accepts_and_forwards_explicit_task_result_id(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        observed = {}

        def reply(**kwargs):
            observed.update(kwargs)
            return {"status": "completed", "answer": "ok"}

        self.app.conversations.reply = reply
        status, data, _ = self.request(
            "POST", f"/v1/conversations/{cid}/messages",
            {"content": "Use this result", "request_id": "task-result-api",
             "expected_version": 0, "task_result_id": "task-123"},
            self.issued.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["answer"], "ok")
        self.assertEqual(observed["task_result_id"], "task-123")
        self.assertEqual(observed["owner_id"], self.user.user_id)
        self.assertEqual(observed["conversation_id"], cid)

    def test_message_endpoints_reject_invalid_task_result_ids(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        for path in (
            f"/v1/conversations/{cid}/messages",
            f"/v1/conversations/{cid}/messages/stream",
        ):
            for invalid in ("", "x" * 129, 42, False, [], {}):
                with self.subTest(path=path, invalid=invalid):
                    status, data, _ = self.request(
                        "POST", path,
                        {"content": "Do not accept invalid context",
                         "request_id": "invalid-task-result-" + str(len(str(invalid))),
                         "expected_version": 0, "task_result_id": invalid},
                        self.issued.token,
                    )
                    self.assertEqual(status, 400)
                    self.assertEqual(data, {"error": "invalid_request"})

    def test_stream_endpoint_forwards_explicit_task_result_id(self):
        conversation = self.app.conversations.create(owner_id=self.user.user_id)
        cid = conversation["conversation_id"]
        observed = {}

        def reply(**kwargs):
            observed.update(kwargs)
            return {"status": "completed", "answer": "streamed", "version": 2}

        self.app.conversations.reply = reply

        async def run():
            body = json.dumps({
                "content": "Use selected task", "request_id": "stream-task-result",
                "expected_version": 0, "task_result_id": "task-stream-123",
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
        self.assertEqual(observed["task_result_id"], "task-stream-123")
        self.assertEqual(observed["owner_id"], self.user.user_id)
        self.assertEqual(observed["conversation_id"], cid)



if __name__ == "__main__":
    unittest.main()
