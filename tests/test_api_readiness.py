"""Production-only readiness endpoint tests for audit checkpoint integrity."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from api.runtime import ConversationRuntime
from core.auth import BuiltInAuthService
from core.authorization import AuthorizationDecision
from core.authorization_audit import AuthorizationAuditCheckpoint, SQLiteAuthorizationAuditLog
from core.authorization_gateway import AuthorizationGateway
from core.authorization import AuthorizationRequest, Principal
from core.production_security import ProductionSecurityContext


class MemoryAnchor:
    """Test-only anchor; never suitable for production deployment."""

    def __init__(self):
        self.value = None

    def publish(self, checkpoint):
        if self.value is not None and checkpoint.event_id < self.value.event_id:
            raise ValueError("checkpoint_rollback")
        self.value = checkpoint

    def latest(self):
        return self.value


class AllowPolicy:
    def authorize(self, request):
        return AuthorizationDecision(True, "decision-1", "policy-v1", "allowed")


class ProductionReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.audit = SQLiteAuthorizationAuditLog(str(root / "authorization-audit.sqlite3"))
        self.anchor = MemoryAnchor()
        self.audit.publish_checkpoint(self.anchor)
        gateway = AuthorizationGateway(AllowPolicy(), audit=self.audit)
        self.security = ProductionSecurityContext(
            authorization_gateway=gateway,
            principal_for_actor=lambda actor: Principal(actor, "human"),
            principal_for_worker=lambda worker: Principal(
                worker, "workload", tenant_id="tenant-1", agent_id="agent-1",
            ),
            policy_revision="policy-v1",
            audit_anchor=self.anchor,
        )
        application = SimpleNamespace(store=object(), close=lambda: None)
        self.runtime = ConversationRuntime(
            lambda scope, receive, send: None,
            application,
            rate_limit_database_path=self.auth.database_path,
            rate_limit_bucket_hasher=self.auth.rate_limit_bucket_hash,
            production_security=self.security,
        )

    def tearDown(self):
        self.runtime.close()
        self.tmp.cleanup()

    def request(self):
        messages = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        asyncio.run(self.runtime(
            {"type": "http", "method": "GET", "path": "/health/ready", "headers": []},
            receive, send,
        ))
        return messages

    def test_ready_returns_200_for_verified_fresh_checkpoint(self):
        messages = self.request()
        self.assertEqual(messages[0]["status"], 200)
        self.assertIn((b"cache-control", b"no-store"), messages[0]["headers"])
        payload = json.loads(messages[1]["body"])
        self.assertEqual(payload, {
            "status": "ready", "checks": {"authorization_audit": "ok"},
        })

    def test_ready_returns_503_for_stale_external_checkpoint(self):
        current = self.audit.checkpoint()
        self.anchor.value = AuthorizationAuditCheckpoint(
            current.event_id, current.event_hash,
            (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
        )
        messages = self.request()
        self.assertEqual(messages[0]["status"], 503)
        payload = json.loads(messages[1]["body"])
        self.assertEqual(payload["checks"]["authorization_audit"], "failed")

    def test_ready_returns_503_after_local_audit_tampering(self):
        self.audit(
            AuthorizationRequest(Principal("alice", "human"), "task:read", "task:one"),
            AuthorizationDecision(True, "decision-2", "policy-v1", "allowed"),
        )
        with closing(sqlite3.connect(self.audit.database_path)) as db, db:
            db.execute("UPDATE authorization_audit_events SET reason_code='tampered'")
        messages = self.request()
        self.assertEqual(messages[0]["status"], 503)
        payload = json.loads(messages[1]["body"])
        self.assertEqual(payload, {
            "status": "not_ready", "checks": {"authorization_audit": "failed"},
        })
        self.assertNotIn(b"tampered", messages[1]["body"])


if __name__ == "__main__":
    unittest.main()
