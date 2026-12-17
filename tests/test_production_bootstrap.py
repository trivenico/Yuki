import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core.authorization import AuthorizationDecision, AuthorizationRequest, Principal
from core.authorization_audit import AuthorizationAuditCheckpoint
from api.production_bootstrap import build_production_security_context


class _ProvisionedAnchor:
    def __init__(self):
        self.checkpoint = AuthorizationAuditCheckpoint(
            0, "0" * 64, datetime.now(timezone.utc).isoformat(),
        )

    def publish(self, checkpoint):
        if checkpoint.event_id < self.checkpoint.event_id:
            raise ValueError("checkpoint_rollback")
        if checkpoint.event_id == self.checkpoint.event_id and checkpoint.event_hash != self.checkpoint.event_hash:
            raise ValueError("checkpoint_conflict")
        self.checkpoint = checkpoint

    def latest(self):
        return self.checkpoint


class _AllowPolicy:
    def authorize(self, request):
        return AuthorizationDecision(True, "decision-1", "policy-v1", "allowed")


class ProductionBootstrapTests(unittest.TestCase):
    def test_builds_context_with_durable_audit_and_injected_trust(self):
        with tempfile.TemporaryDirectory() as directory:
            context = build_production_security_context(
                audit_database_path=Path(directory) / "audit.sqlite3",
                policy=_AllowPolicy(),
                principal_for_actor=lambda actor: Principal(actor, "human"),
                principal_for_worker=lambda worker: Principal(
                    worker, "workload", tenant_id="owner", agent_id="worker",
                ),
                policy_revision="policy-v1",
                audit_anchor=_ProvisionedAnchor(),
            )
            self.assertEqual(context.require_actor("owner").kind, "human")
            self.assertEqual(context.require_worker("worker").kind, "workload")
            decision = context.authorization_gateway.require(AuthorizationRequest(
                principal=context.require_actor("owner"),
                action="conversation.read",
                resource="conversation:owner:1",
                expected_policy_revision="policy-v1",
            ))
            self.assertTrue(decision.allowed)
            self.assertTrue(context.authorization_gateway.audit_writer.verify_chain())
            self.assertEqual(context.authorization_gateway.audit_writer.checkpoint().event_id, 1)

    def test_rejects_relative_audit_path_before_creating_context(self):
        with self.assertRaisesRegex(ValueError, "must_be_absolute"):
            build_production_security_context(
                audit_database_path="audit.sqlite3",
                policy=_AllowPolicy(),
                principal_for_actor=lambda actor: Principal(actor, "human"),
                principal_for_worker=lambda worker: Principal(
                    worker, "workload", tenant_id="owner", agent_id="worker",
                ),
                policy_revision="policy-v1",
                audit_anchor=_ProvisionedAnchor(),
            )

    def test_does_not_create_or_reset_unprovisioned_anchor(self):
        class MissingAnchor:
            def publish(self, checkpoint):
                raise AssertionError("must_not_initialize_anchor")

            def latest(self):
                return None

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "integrity verification failed"):
                build_production_security_context(
                    audit_database_path=Path(directory) / "audit.sqlite3",
                    policy=_AllowPolicy(),
                    principal_for_actor=lambda actor: Principal(actor, "human"),
                    principal_for_worker=lambda worker: Principal(
                        worker, "workload", tenant_id="owner", agent_id="worker",
                    ),
                    policy_revision="policy-v1",
                    audit_anchor=MissingAnchor(),
                )


if __name__ == "__main__":
    unittest.main()
