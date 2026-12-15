import tempfile
import unittest
from pathlib import Path

from core.authorization import AuthorizationDecision, Principal
from core.authorization_audit import SQLiteAuthorizationAuditLog
from core.authorization_gateway import AuthorizationGateway
from core.production_security import ProductionSecurityContext


class Policy:
    def authorize(self, request):
        return AuthorizationDecision(True, "decision-1", "revision-1", "allowed")


class ProductionSecurityContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        audit = SQLiteAuthorizationAuditLog(Path(self.tmp.name) / "audit.sqlite3")
        self.gateway = AuthorizationGateway(Policy(), audit=audit)

    def tearDown(self):
        self.tmp.cleanup()

    def context(self, **overrides):
        values = {
            "authorization_gateway": self.gateway,
            "principal_for_actor": lambda actor: Principal(actor, "human"),
            "principal_for_worker": lambda worker: Principal(
                worker, "workload", tenant_id="tenant-1", agent_id="agent-1",
                permissions=frozenset({"task:progress"}),
            ),
            "policy_revision": "revision-1",
        }
        values.update(overrides)
        return ProductionSecurityContext(**values)

    def test_resolves_authenticated_actor_without_changing_identity(self):
        self.assertEqual(self.context().require_actor("alice").principal_id, "alice")

    def test_rejects_actor_resolver_identity_mismatch(self):
        context = self.context(principal_for_actor=lambda _: Principal("mallory", "human"))
        with self.assertRaises(PermissionError):
            context.require_actor("alice")

    def test_resolves_scoped_workload_principal(self):
        principal = self.context().require_worker("worker-1")
        self.assertEqual(principal.kind, "workload")
        self.assertEqual(principal.agent_id, "agent-1")

    def test_rejects_human_or_unscoped_worker_principal(self):
        for principal in (
            Principal("worker-1", "human"),
            Principal("worker-1", "workload", tenant_id="tenant-1"),
        ):
            with self.subTest(principal=principal), self.assertRaises(PermissionError):
                self.context(principal_for_worker=lambda _, p=principal: p).require_worker("worker-1")

    def test_rejects_noop_or_non_durable_audit_sink(self):
        gateway = AuthorizationGateway(Policy(), audit=lambda *_: None)
        with self.assertRaisesRegex(TypeError, "durable SQLiteAuthorizationAuditLog"):
            self.context(authorization_gateway=gateway)

    def test_rejects_missing_resolvers_and_invalid_policy_revision(self):
        with self.assertRaises(TypeError):
            self.context(principal_for_worker=None)
        with self.assertRaises(ValueError):
            self.context(policy_revision=" ")


if __name__ == "__main__":
    unittest.main()
