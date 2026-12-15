"""Strict production API composition regression tests."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from api.runtime import build_conversation_runtime
from automation.workflow_store import WorkflowConflict
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.authorization import AuthorizationDecision, Principal
from core.authorization_audit import SQLiteAuthorizationAuditLog
from core.authorization_gateway import AuthorizationGateway
from core.guarded_tool_runtime import GuardedToolRuntime
from core.production_security import ProductionSecurityContext
from core.structured_tool_protocol import StructuredToolProtocol
from providers.authorized_agent_adapter import AuthorizedProviderAgentAdapter


class MemoryAnchor:
    def __init__(self):
        self.value = None

    def publish(self, checkpoint):
        if self.value is not None and checkpoint.event_id < self.value.event_id:
            raise ValueError("checkpoint_rollback")
        self.value = checkpoint

    def latest(self):
        return self.value


class Policy:
    def __init__(self, revision="policy-v1"):
        self.revision = revision

    def authorize(self, request):
        return AuthorizationDecision(True, "decision-1", self.revision, "allowed")


class FakeProvider:
    model = "test-model"

    def generate_chat(self, **kwargs):
        return {"text": "ok", "tool_calls": {"tool_calls": []}}


def _local_loop():
    def model(**kwargs):
        return {"text": "local", "tool_calls": {"tool_calls": []}}
    return AgentExecutionLoop(model, StructuredToolProtocol(GuardedToolRuntime({}, _DenyAll())))


class _DenyAll:
    def authorize_tool(self, name):
        return False


def _strict_loop(gateway, principal, tool_revision="policy-v1", provider_revision="policy-v1"):
    provider = AuthorizedProviderAgentAdapter(
        FakeProvider(),
        authorization_gateway=gateway,
        principal=principal,
        provider_name="test-provider",
        policy_revision=provider_revision,
    )
    tools = GuardedToolRuntime(
        {}, gateway, principal=principal, policy_revision=tool_revision,
    )
    return AgentExecutionLoop(provider, StructuredToolProtocol(tools))


class StrictProductionCompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(self.root / "auth.sqlite3"), password_iterations=100_000)
        self.audit = SQLiteAuthorizationAuditLog(str(self.root / "authorization-audit.sqlite3"))
        self.anchor = MemoryAnchor()
        self.audit.publish_checkpoint(self.anchor)
        self.policy = Policy()
        self.gateway = AuthorizationGateway(self.policy, audit=self.audit)
        self.security = ProductionSecurityContext(
            authorization_gateway=self.gateway,
            principal_for_actor=lambda actor: Principal(actor, "human", tenant_id="tenant-1"),
            principal_for_worker=lambda worker: Principal(
                worker, "workload", tenant_id="tenant-1", agent_id="agent-1",
            ),
            policy_revision="policy-v1",
            audit_anchor=self.anchor,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, factory, **overrides):
        values = {
            "config": {"storage_backend": "sqlite", "workspace": str(self.root)},
            "auth_service": self.auth,
            "agent_loop": _local_loop(),
            "agent_loop_for_owner": factory,
            "production_security": self.security,
            "require_central_authorization": True,
        }
        values.update(overrides)
        return build_conversation_runtime(**values)

    def test_strict_runtime_requires_host_security_context(self):
        with self.assertRaisesRegex(ValueError, "production_runtime_requires_security_context"):
            build_conversation_runtime(
                {"storage_backend": "sqlite", "workspace": str(self.root)},
                auth_service=self.auth,
                agent_loop=_local_loop(),
                require_central_authorization=True,
            )

    def test_strict_runtime_accepts_matching_gateway_principal_and_revision(self):
        runtime = self.build(
            lambda owner: _strict_loop(
                self.gateway, self.security.require_actor(owner),
            )
        )
        try:
            loop = runtime.application.conversations.agent_loop_for_owner("alice")
            self.assertIs(loop.guarded_tool_runtime.authorization_gateway, self.gateway)
            self.assertEqual(loop.guarded_tool_runtime.policy_revision, "policy-v1")
        finally:
            runtime.close()

    def test_strict_runtime_rejects_stale_tool_policy_revision(self):
        runtime = self.build(
            lambda owner: _strict_loop(
                self.gateway, self.security.require_actor(owner),
                tool_revision="policy-v0", provider_revision="policy-v1",
            )
        )
        try:
            with self.assertRaisesRegex(ValueError, "owner_agent_loop_policy_revision_mismatch"):
                runtime.application.conversations.agent_loop_for_owner("alice")
        finally:
            runtime.close()

    def test_strict_runtime_rejects_stale_provider_policy_revision(self):
        runtime = self.build(
            lambda owner: _strict_loop(
                self.gateway, self.security.require_actor(owner),
                tool_revision="policy-v1", provider_revision="policy-v0",
            )
        )
        try:
            with self.assertRaisesRegex(ValueError, "owner_provider_adapter_policy_revision_mismatch"):
                runtime.application.conversations.agent_loop_for_owner("alice")
        finally:
            runtime.close()

    def test_strict_runtime_rejects_unsupported_mcp_surface(self):
        with self.assertRaisesRegex(ValueError, "production_mcp_runtime_requires_shared_central_authorization"):
            self.build(
                lambda owner: _strict_loop(self.gateway, self.security.require_actor(owner)),
                mcp_runtime=object(),
            )


if __name__ == "__main__":
    unittest.main()
