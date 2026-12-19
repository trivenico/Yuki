from __future__ import annotations

import tempfile
import unittest
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

from api.runtime import build_conversation_runtime
from core.agent_execution_loop import AgentExecutionLoop
from core.authorization import AuthorizationDecision, AuthorizationRequest, Principal
from core.authorization_audit import SQLiteAuthorizationAuditLog
from core.authorization_gateway import AuthorizationGateway
from core.auth import BuiltInAuthService
from core.guarded_tool_runtime import GuardedToolRuntime
from core.production_security import ProductionSecurityContext
from core.structured_tool_protocol import StructuredToolProtocol
from providers.authorized_agent_adapter import AuthorizedProviderAgentAdapter


class AllowPolicy:
    def authorize(self, request):
        return AuthorizationDecision(True, "decision-1", "revision-1", "allowed")


class MemoryAnchor:
    def __init__(self):
        self.value = None

    def publish(self, checkpoint):
        if self.value is not None and checkpoint.event_id < self.value.event_id:
            raise ValueError("checkpoint_rollback")
        self.value = checkpoint

    def latest(self):
        return self.value


class Provider:
    model = "test-model"

    def __init__(self):
        self.calls = []

    def generate_chat(self, **kwargs):
        self.calls.append(kwargs)
        return {"text": "ok", "tool_calls": {"tool_calls": []}}


def make_security(root):
    audit = SQLiteAuthorizationAuditLog(str(root / "authorization-audit.sqlite3"))
    anchor = MemoryAnchor()
    audit.publish_checkpoint(anchor)
    gateway = AuthorizationGateway(AllowPolicy(), audit=audit)
    actor = Principal("alice", "human", tenant_id="tenant-1")
    security = ProductionSecurityContext(
        authorization_gateway=gateway,
        principal_for_actor=lambda owner: actor if owner == "alice" else Principal(owner, "human"),
        principal_for_worker=lambda worker: Principal(
            worker, "workload", tenant_id="tenant-1", agent_id="worker-agent",
        ),
        policy_revision="revision-1",
        audit_anchor=anchor,
    )
    return gateway, actor, security


def make_loop(gateway, principal, *, tool_revision="revision-1", provider_revision="revision-1",
              knowledge_handler=None, knowledge_context_required=True):
    tools = {"knowledge_search": knowledge_handler} if knowledge_handler is not None else {}
    protected = (frozenset({"knowledge_search"}) if knowledge_handler is not None and knowledge_context_required else frozenset())
    legacy = frozenset() if knowledge_context_required else frozenset({"knowledge_search"})
    guarded = GuardedToolRuntime(
        tools, gateway, principal=principal, policy_revision=tool_revision,
        context_required_tools=protected, legacy_tools=legacy,
    )
    provider = Provider()
    adapter = AuthorizedProviderAgentAdapter(
        provider, authorization_gateway=gateway, principal=principal,
        policy_revision=provider_revision,
    )
    loop = AgentExecutionLoop(adapter, StructuredToolProtocol(guarded))
    return loop, provider


class StrictConversationRuntimeSecurityTests(unittest.TestCase):
    def _base(self, root, **kwargs):
        auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        return build_conversation_runtime(
            {"storage_backend": "sqlite", "workspace": str(root)},
            auth_service=auth,
            agent_loop=AgentExecutionLoop(
                lambda **_: {"text": "unused", "tool_calls": {"tool_calls": []}},
                StructuredToolProtocol(GuardedToolRuntime({}, type("Deny", (), {
                    "authorize_tool": lambda self, name: False,
                })())),
            ),
            **kwargs,
        )

    def test_strict_mode_requires_security_context_before_runtime_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "production_runtime_requires_security_context"):
                self._base(root, require_central_authorization=True)

    def test_strict_mode_requires_owner_scoped_factory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, security = make_security(root)
            with self.assertRaisesRegex(ValueError, "production_runtime_requires_owner_scoped_authorized_agent_loops"):
                self._base(root, production_security=security, require_central_authorization=True)

    def test_knowledge_search_is_exposed_only_when_owner_loop_registers_guarded_handler(self):
        class KnowledgeHandler:
            def __call__(self, argument):
                raise PermissionError("context required")
            def invoke_with_context(self, argument, context):
                return '{"trust":"untrusted_retrieval_evidence"}'

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gateway, principal, security = make_security(root)
            runtime = self._base(
                root, production_security=security, require_central_authorization=True,
                knowledge_search_enabled=True,
                agent_loop_for_owner=lambda owner: make_loop(
                    gateway, principal, knowledge_handler=KnowledgeHandler(),
                )[0],
            )
            try:
                definitions = runtime.app.tools_for_user(type("Owner", (), {"user_id": "alice"})())
                self.assertEqual(len(definitions), 1)
                function = definitions[0]["function"]
                self.assertEqual(function["name"], "knowledge_search")
                self.assertEqual(function["parameters"]["required"], ["query"])
                self.assertEqual(function["parameters"]["properties"]["query"]["maxLength"], 2000)
                self.assertEqual(function["parameters"]["properties"]["limit"]["maximum"], 5)
                self.assertFalse(function["parameters"]["additionalProperties"])
                self.assertIs(
                    runtime.application.conversations.agent_loop_for_owner("alice").guarded_tool_runtime
                    .authorization_gateway,
                    gateway,
                )
            finally:
                runtime.close()

    def test_knowledge_search_enabled_rejects_loop_without_registered_handler(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gateway, principal, security = make_security(root)
            runtime = self._base(
                root, production_security=security, require_central_authorization=True,
                knowledge_search_enabled=True,
                agent_loop_for_owner=lambda owner: make_loop(gateway, principal)[0],
            )
            try:
                with self.assertRaisesRegex(ValueError, "missing_context_required_knowledge_search"):
                    runtime.application.conversations.agent_loop_for_owner("alice")
            finally:
                runtime.close()

    def test_knowledge_search_rejects_legacy_non_context_handler(self):
        class LegacyKnowledgeHandler:
            def __call__(self, argument):
                return '{"trust":"untrusted_retrieval_evidence"}'

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gateway, principal, security = make_security(root)
            runtime = self._base(
                root, production_security=security, require_central_authorization=True,
                knowledge_search_enabled=True,
                agent_loop_for_owner=lambda owner: make_loop(
                    gateway, principal, knowledge_handler=LegacyKnowledgeHandler(),
                    knowledge_context_required=False,
                )[0],
            )
            try:
                with self.assertRaisesRegex(ValueError, "missing_context_required_knowledge_search"):
                    runtime.application.conversations.agent_loop_for_owner("alice")
            finally:
                runtime.close()

    def test_knowledge_search_cannot_be_enabled_outside_strict_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "knowledge_search_requires_central_authorization"):
                self._base(root, knowledge_search_enabled=True)

    def test_stale_tool_policy_revision_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gateway, principal, security = make_security(root)
            runtime = self._base(
                root,
                production_security=security,
                require_central_authorization=True,
                agent_loop_for_owner=lambda owner: make_loop(
                    gateway, principal, tool_revision="revision-old",
                )[0],
            )
            try:
                with self.assertRaisesRegex(ValueError, "owner_agent_loop_policy_revision_mismatch"):
                    runtime.application.conversations.agent_loop_for_owner("alice")
            finally:
                runtime.close()

    def test_stale_provider_policy_revision_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gateway, principal, security = make_security(root)
            runtime = self._base(
                root,
                production_security=security,
                require_central_authorization=True,
                agent_loop_for_owner=lambda owner: make_loop(
                    gateway, principal, provider_revision="revision-old",
                )[0],
            )
            try:
                with self.assertRaisesRegex(ValueError, "owner_provider_adapter_policy_revision_mismatch"):
                    runtime.application.conversations.agent_loop_for_owner("alice")
            finally:
                runtime.close()

    def _readiness_runtime(self, root):
        gateway, principal, security = make_security(root)
        runtime = self._base(
            root,
            production_security=security,
            require_central_authorization=True,
            agent_loop_for_owner=lambda owner: make_loop(gateway, principal)[0],
        )
        return runtime, gateway

    def test_production_readiness_returns_200_for_verified_audit_anchor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime, _gateway = self._readiness_runtime(root)
            events = []
            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}
            async def send(message):
                events.append(message)
            asyncio.run(runtime(
                {"type": "http", "method": "GET", "path": "/health/ready", "headers": []},
                receive, send,
            ))
            self.assertEqual(events[0]["status"], 200)
            headers = dict(events[0]["headers"])
            self.assertEqual(headers[b"cache-control"], b"no-store")
            self.assertIn(b'"authorization_audit":"ok"', events[1]["body"])
            runtime.close()

    def test_production_readiness_returns_503_after_audit_chain_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime, gateway = self._readiness_runtime(root)
            request = AuthorizationRequest(Principal("alice", "human"), "task:read", "task:one")
            gateway.authorize(request)
            audit_path = gateway.audit_writer.database_path
            with closing(sqlite3.connect(audit_path)) as db, db:
                db.execute("UPDATE authorization_audit_events SET reason_code='tampered'")
            events = []
            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}
            async def send(message):
                events.append(message)
            asyncio.run(runtime(
                {"type": "http", "method": "GET", "path": "/health/ready", "headers": []},
                receive, send,
            ))
            self.assertEqual(events[0]["status"], 503)
            self.assertIn(b'"authorization_audit":"failed"', events[1]["body"])
            self.assertNotIn(b"tampered", events[1]["body"])
            runtime.close()

    def test_matching_owner_loop_uses_shared_gateway_and_durable_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gateway, principal, security = make_security(root)
            holder = {}
            def factory(owner):
                loop, provider = make_loop(gateway, principal)
                holder["provider"] = provider
                return loop
            runtime = self._base(
                root, production_security=security,
                require_central_authorization=True, agent_loop_for_owner=factory,
            )
            try:
                loop = runtime.application.conversations.agent_loop_for_owner("alice")
                loop.model(messages=[{"role": "user", "content": "hello"}], tools=[])
                self.assertEqual(len(holder["provider"].calls), 1)
                self.assertTrue(security.authorization_gateway.audit_writer.verify_chain())
            finally:
                runtime.close()


if __name__ == "__main__":
    unittest.main()
