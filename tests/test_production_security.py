import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.authorization import Principal
from core.authorization_audit import AuthorizationAuditCheckpoint, SQLiteAuthorizationAuditLog
from core.authorization_gateway import AuthorizationGateway
from core.production_security import ProductionSecurityContext


class MemoryAnchor:
    def __init__(self, checkpoint=None):
        self.value = checkpoint

    def publish(self, checkpoint):
        if self.value is not None:
            if checkpoint.event_id < self.value.event_id:
                raise ValueError("checkpoint_rollback")
            if checkpoint.event_id == self.value.event_id and checkpoint.event_hash != self.value.event_hash:
                raise ValueError("checkpoint_conflict")
        self.value = checkpoint

    def latest(self):
        return self.value


class Policy:
    def authorize(self, request):
        raise AssertionError("policy is not called by identity resolvers")


class ProductionSecurityContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.audit = SQLiteAuthorizationAuditLog(str(self.root / "authorization-audit.sqlite3"))
        self.anchor = MemoryAnchor()
        self.audit.publish_checkpoint(self.anchor)
        self.gateway = AuthorizationGateway(Policy(), audit=self.audit)

    def context(self, **overrides):
        values = {
            "authorization_gateway": self.gateway,
            "principal_for_actor": lambda actor: Principal(actor, "human"),
            "principal_for_worker": lambda worker: Principal(
                worker, "workload", tenant_id="tenant-1", agent_id="agent-1",
            ),
            "policy_revision": "revision-1",
            "audit_anchor": self.anchor,
        }
        values.update(overrides)
        return ProductionSecurityContext(**values)

    def test_requires_durable_audit_and_independent_anchor(self):
        with self.assertRaisesRegex(TypeError, "durable SQLiteAuthorizationAuditLog"):
            self.context(authorization_gateway=AuthorizationGateway(Policy(), audit=lambda *_: None))
        with self.assertRaisesRegex(TypeError, "independent AuthorizationAuditAnchor"):
            self.context(audit_anchor=object())

    def test_rejects_missing_or_mismatched_checkpoint(self):
        with self.assertRaisesRegex(RuntimeError, "audit integrity verification failed"):
            self.context(audit_anchor=MemoryAnchor())
        bad = MemoryAnchor(AuthorizationAuditCheckpoint(0, "f" * 64, datetime.now(timezone.utc).isoformat()))
        with self.assertRaisesRegex(RuntimeError, "audit integrity verification failed"):
            self.context(audit_anchor=bad)

    def test_rejects_stale_and_invalid_checkpoint_freshness(self):
        stale = MemoryAnchor(AuthorizationAuditCheckpoint(
            0, "0" * 64, (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
        ))
        with self.assertRaisesRegex(RuntimeError, "audit integrity verification failed"):
            self.context(audit_anchor=stale)
        with self.assertRaisesRegex(ValueError, "positive finite number"):
            self.context(audit_checkpoint_max_age_seconds=float("inf"))

    def test_rechecks_audit_integrity_after_context_creation(self):
        context = self.context()
        self.anchor.value = AuthorizationAuditCheckpoint(
            0, "f" * 64, datetime.now(timezone.utc).isoformat(),
        )
        with self.assertRaisesRegex(RuntimeError, "audit integrity verification failed"):
            context.verify_audit_integrity()

    def test_exposes_checkpoint_maintenance_bound_to_context(self):
        context = self.context()
        maintenance = context.audit_maintenance()
        self.assertIs(maintenance.audit_log, context.authorization_gateway.audit_writer)
        self.assertIs(maintenance.anchor, context.audit_anchor)

    def test_resolves_human_and_workload_principals(self):
        context = self.context()
        self.assertEqual(context.require_actor("alice").principal_id, "alice")
        worker = context.require_worker("worker-1")
        self.assertEqual(worker.kind, "workload")
        self.assertEqual(worker.agent_id, "agent-1")

    def test_rejects_actor_or_worker_identity_mismatch(self):
        with self.assertRaises(PermissionError):
            self.context(principal_for_actor=lambda _: Principal("mallory", "human")).require_actor("alice")
        with self.assertRaises(PermissionError):
            self.context(principal_for_worker=lambda _: Principal("worker-1", "human")).require_worker("worker-1")

    def test_rejects_missing_resolvers_and_invalid_policy_revision(self):
        with self.assertRaises(TypeError):
            self.context(principal_for_worker=None)
        with self.assertRaises(ValueError):
            self.context(policy_revision=" ")


if __name__ == "__main__":
    unittest.main()
