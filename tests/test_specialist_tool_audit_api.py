import asyncio
import hashlib
import hmac
import json
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest
from contextlib import closing
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from api.specialist_tool_audit import AuthenticatedSpecialistToolAuditAPI
from automation.specialist_tool_audit import SpecialistToolAuditStore
from core.proactive_alerts import ProactiveAlertStore
from automation.notification_checkpoint_archive import NotificationReconciliationCheckpointArchiver
from automation.recovery_rehearsal_evidence import RecoveryRehearsalEvidenceVerifier
from automation.recovery_archive_retention import RecoveryArchiveRetentionMonitor
from automation.recovery_rehearsal_producer import (
    BackupVerificationResult, IsolatedRehearsalResult, RecoveryRehearsalEvidenceProducer,
)


class FakeAuth:
    def resolve_session(self, token):
        users = {
            "operator": SimpleNamespace(permissions=frozenset({"agents:read"})),
            "admin": SimpleNamespace(user_id="operator-123", permissions=frozenset({"agents:read", "agents:manage"})),
            "approver": SimpleNamespace(user_id="operator-456", permissions=frozenset({"agents:read", "agents:manage"})),
            "user": SimpleNamespace(permissions=frozenset()),
        }
        return users.get(token)


class SpecialistToolAuditAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SpecialistToolAuditStore(str(Path(self.tmp.name) / "audit.sqlite"))
        self.alert_store = ProactiveAlertStore(Path(self.tmp.name) / "alerts.sqlite")
        self.app = AuthenticatedSpecialistToolAuditAPI(None, FakeAuth(), self.store, self.alert_store)
        self.correlation = str(uuid.uuid4())
        self.store.append(correlation_id=self.correlation, event_type="invocation_started",
                          outcome="started", payload={"agent_id": "research"})
        self.store.append(correlation_id=self.correlation, event_type="tool_execution",
                          outcome="completed", payload={"agent_id": "research", "tool": "workspace.read"})
        self.store.append(correlation_id=str(uuid.uuid4()), event_type="invocation_started",
                          outcome="started", payload={"agent_id": "planner"})

    def request(self, method, path, *, token="operator", query=b"", body=b""):
        messages = [{"type": "http.request", "body": body, "more_body": False}]
        sent = []

        async def receive():
            return messages.pop(0)

        async def send(message):
            sent.append(message)

        asyncio.run(self.app({
            "type": "http", "method": method, "path": path, "query_string": query,
            "headers": [(b"authorization", f"Bearer {token}".encode())],
        }, receive, send))
        return sent[0]["status"], json.loads(sent[1].get("body", b"{}") or b"{}")

    def test_recovery_archive_retention_scan_and_alert_history_are_admin_only(self):
        class Verifier:
            def verify_archive(self, receipt):
                return {"valid": True, "retention_until": "2026-12-01T00:00:00+00:00"}
        monitor = RecoveryArchiveRetentionMonitor(
            archiver=Verifier(), database_path=str(Path(self.tmp.name) / "retention.sqlite"),
            warning_days=10,
        )
        app = AuthenticatedSpecialistToolAuditAPI(None, FakeAuth(), self.store, self.alert_store,
                                                  recovery_archive_retention_monitor=monitor)
        original = self.app
        self.app = app
        self.addCleanup(lambda: setattr(self, "app", original))
        path = "/v1/specialist-tool-audit/recovery-archives/retention"
        receipt = {"payload": {"object_key": "archive/key", "version_id": "v1"}}
        status, result = self.request("POST", path, token="admin",
                                      body=json.dumps({"receipts": [receipt]}).encode())
        self.assertEqual(status, 200)
        self.assertEqual(result["retention_scan"]["alerts_created"], 1)
        self.assertFalse(result["retention_scan"]["provider_retention_modified"])
        status, result = self.request("GET", path, token="admin")
        self.assertEqual(status, 200)
        self.assertEqual(result["alerts"][0]["status"], "expired")
        self.assertEqual(self.request("GET", path)[0], 403)
        self.assertEqual(self.request("POST", path, token="admin", query=b"bad=1",
                                      body=json.dumps({"receipts": [receipt]}).encode())[0], 400)

    def test_notification_operations_are_admin_only_aggregate_and_read_only(self):
        self.alert_store.observe(
            owner_id="private-owner", category="specialist_incident",
            subject="secret-agent:opened", message="private notification body",
            notifications_enabled=True, now=datetime(2026, 12, 7, 11, tzinfo=timezone.utc),
        )
        status, result = self.request(
            "GET", "/v1/specialist-tool-audit/notification-operations", token="admin",
        )
        self.assertEqual(status, 200)
        metrics = result["notification_operations"]
        self.assertEqual(metrics["counts_by_status"]["pending"], 1)
        self.assertEqual(metrics["due_pending"], 1)
        serialized = json.dumps(metrics)
        for private_value in ("private-owner", "secret-agent", "private notification body"):
            self.assertNotIn(private_value, serialized)
        self.assertEqual(
            self.request("GET", "/v1/specialist-tool-audit/notification-operations")[0], 403,
        )
        self.assertEqual(
            self.request("POST", "/v1/specialist-tool-audit/notification-operations", token="admin")[0],
            405,
        )
        self.assertEqual(
            self.request("GET", "/v1/specialist-tool-audit/notification-operations",
                         token="admin", query=b"limit=999")[0], 400,
        )
        self.assertEqual(
            self.alert_store.notification_history(owner_id="private-owner")[0]["status"], "pending",
        )

    def test_expired_notification_reconciliation_requires_operator_decision_and_evidence(self):
        created = datetime.now(timezone.utc) - timedelta(minutes=5)
        self.alert_store.observe(
            owner_id="private-owner", category="specialist_incident",
            subject="secret-agent:opened", message="private notification body",
            notifications_enabled=True, now=created,
        )
        claimed = self.alert_store.claim_notification(owner_id="private-owner", now=created)
        path = "/v1/specialist-tool-audit/notification-reconciliation/expired"
        status, result = self.request("GET", path, token="admin")
        self.assertEqual(status, 200)
        item = result["expired_claims"][0]
        self.assertEqual(item["notification_id"], claimed["notification_id"])
        self.assertNotIn("message", item)
        self.assertNotIn("owner_id", item)
        self.assertNotIn("lease_token", item)
        status, _ = self.request(
            "POST", "/v1/specialist-tool-audit/notification-reconciliation/"
                    + claimed["notification_id"],
            token="operator", body=json.dumps({
                "decision": "confirmed_not_delivered", "evidence_ref": "provider-case-456",
            }).encode(),
        )
        self.assertEqual(status, 403)
        status, result = self.request(
            "POST", "/v1/specialist-tool-audit/notification-reconciliation/"
                    + claimed["notification_id"],
            token="admin", body=json.dumps({
                "decision": "confirmed_not_delivered", "evidence_ref": "provider-case-456",
            }).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["reconciliation"]["decision"], "confirmed_not_delivered")
        history = self.alert_store.notification_reconciliation_history(
            notification_id=claimed["notification_id"],
        )
        self.assertEqual(history[0]["actor_id"], "operator-123")
        self.assertEqual(history[0]["evidence_ref"], "provider-case-456")
        self.assertEqual(
            self.alert_store.notification_history(owner_id="private-owner")[0]["status"],
            "pending",
        )
        self.assertEqual(
            self.alert_store.claim_notification(owner_id="private-owner", now=datetime.now(timezone.utc))["notification_id"],
            claimed["notification_id"],
        )

    def test_agent_filter_and_correlation_trace(self):
        status, result = self.request("GET", "/v1/specialist-tool-audit", query=b"agent_id=research")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["capacity"]["entries"], 3)
        status, result = self.request(
            "GET", f"/v1/specialist-tool-audit/correlations/{self.correlation}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["events"][0]["correlation_id"], self.correlation)

    def test_integrity_and_capacity_status(self):
        status, result = self.request("GET", "/v1/specialist-tool-audit/integrity")
        self.assertEqual(status, 200)
        self.assertTrue(result["integrity"]["valid"])
        status, result = self.request("GET", "/v1/specialist-tool-audit/status")
        self.assertEqual(status, 200)
        self.assertEqual(result["capacity"]["remaining"], 99_997)

    def test_reliability_metrics_are_authenticated_bounded_and_sampled(self):
        for index in range(3):
            correlation = str(uuid.uuid4())
            self.store.append(correlation_id=correlation, event_type="invocation_started",
                              outcome="started", payload={"agent_id": "metrics-research"})
            self.store.append(correlation_id=correlation, event_type="invocation_completed",
                              outcome="completed", payload={"agent_id": "metrics-research",
                                                             "duration_ms": 10 + index})
        status, result = self.request(
            "GET", "/v1/specialist-tool-audit/metrics", query=b"window_seconds=86400",
        )
        self.assertEqual(status, 200)
        metrics = result["metrics"]
        self.assertEqual(metrics["window_seconds"], 86400)
        self.assertGreaterEqual(metrics["event_count"], 6)
        research = next(item for item in metrics["agents"] if item["agent_id"] == "metrics-research")
        self.assertEqual(research["started"], 3)
        self.assertEqual(research["completed"], 3)
        self.assertEqual(research["latency_samples"], 3)
        self.assertEqual(research["latency_min_ms"], 10)
        self.assertEqual(research["latency_max_ms"], 12)
        self.assertFalse(metrics["sample_truncated"])
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/metrics", token="user",
        )[0], 403)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/metrics", query=b"window_seconds=9999999",
        )[0], 400)

    def test_reliability_trends_endpoint_is_authenticated_and_validated(self):
        for index in range(5):
            correlation = str(uuid.uuid4())
            self.store.append(correlation_id=correlation, event_type="invocation_started",
                              outcome="started", payload={"agent_id": "planner"})
            event_type = "invocation_denied" if index == 0 else "invocation_completed"
            outcome = "denied" if index == 0 else "completed"
            self.store.append(correlation_id=correlation, event_type=event_type,
                              outcome=outcome, payload={"agent_id": "planner"})
        status, result = self.request(
            "GET", "/v1/specialist-tool-audit/trends", query=b"days=7",
        )
        self.assertEqual(status, 200)
        planner = next(item for item in result["trends"]["agents"] if item["agent_id"] == "planner")
        self.assertIn("degradation", [day["signal"] for day in planner["days"]])
        self.assertEqual(result["trends"]["signal_policy"]["denied_counts_as_failure"], True)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/trends", token="user",
        )[0], 403)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/trends", query=b"days=31",
        )[0], 400)

    def test_incident_evaluation_requires_manage_and_history_is_readable(self):
        for day_offset in (1, 0):
            occurred_at = (datetime.now(timezone.utc) - timedelta(days=day_offset)).isoformat()
            for index in range(5):
                correlation = str(uuid.uuid4())
                self.store.append(correlation_id=correlation, event_type="invocation_started",
                                  outcome="started", payload={"agent_id": "planner"},
                                  occurred_at=occurred_at)
                event_type = "invocation_failed" if index == 0 else "invocation_completed"
                outcome = "failed" if index == 0 else "completed"
                self.store.append(correlation_id=correlation, event_type=event_type,
                                  outcome=outcome, payload={"agent_id": "planner"},
                                  occurred_at=occurred_at)
        self.assertEqual(self.request(
            "POST", "/v1/specialist-tool-audit/incidents/evaluate", token="operator",
        )[0], 403)
        status, result = self.request(
            "POST", "/v1/specialist-tool-audit/incidents/evaluate", token="admin",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(result["evaluation"]["created"]), 1)
        status, result = self.request(
            "GET", "/v1/specialist-tool-audit/incidents/transitions", token="operator",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(result["transitions"]), 1)
        self.assertEqual(result["transitions"][0]["transition"], "opened")
        self.assertEqual(self.request(
            "POST", "/v1/specialist-tool-audit/incidents/transitions", token="admin",
        )[0], 405)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/incidents/transitions",
            query=b"limit=501", token="operator",
        )[0], 400)
        status, result = self.request(
            "GET", "/v1/specialist-tool-audit/incidents", token="operator",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(result["incidents"]), 1)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/incidents", query=b"status=invalid",
        )[0], 400)
        self.assertEqual(self.request(
            "POST", "/v1/specialist-tool-audit/incidents", token="admin",
        )[0], 405)

    def test_incident_scan_schedule_is_readable_and_manage_only(self):
        path = "/v1/specialist-tool-audit/incidents/schedule"
        status, result = self.request("GET", path, token="operator")
        self.assertEqual(status, 200)
        self.assertFalse(result["schedule"]["enabled"])
        query = b"enabled=true&interval_seconds=900"
        self.assertEqual(self.request(
            "PUT", path, token="operator", query=query,
        )[0], 403)
        status, result = self.request("PUT", path, token="admin", query=query)
        self.assertEqual(status, 200)
        self.assertTrue(result["schedule"]["enabled"])
        self.assertEqual(result["schedule"]["interval_seconds"], 900)
        self.assertEqual(self.request(
            "PUT", path, token="admin", query=b"enabled=maybe&interval_seconds=900",
        )[0], 400)
        self.assertEqual(self.request(
            "PUT", path, token="admin", query=b"enabled=true&interval_seconds=30",
        )[0], 400)

    def test_notification_reconciliation_ledger_rejects_update_and_delete(self):
        created = datetime.now(timezone.utc) - timedelta(minutes=5)
        self.alert_store.observe(
            owner_id="private-owner", category="specialist_incident",
            subject="secret-agent:opened", message="private notification body",
            notifications_enabled=True, now=created,
        )
        claimed = self.alert_store.claim_notification(owner_id="private-owner", now=created)
        result = self.alert_store.reconcile_expired_notification(
            notification_id=claimed["notification_id"], actor_id="operator-123",
            decision="confirmed_delivered", evidence_ref="provider-receipt-789",
            now=datetime.now(timezone.utc),
        )
        self.assertEqual(result["decision"], "confirmed_delivered")
        self.assertEqual(
            self.alert_store.notification_history(owner_id="private-owner")[0]["status"],
            "delivered",
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with closing(self.alert_store._connect()) as db:
                db.execute(
                    "UPDATE proactive_notification_reconciliation SET evidence_ref='tampered' "
                    "WHERE reconciliation_id=?",
                    (result["reconciliation_id"],),
                )
        with self.assertRaises(sqlite3.IntegrityError):
            with closing(self.alert_store._connect()) as db:
                db.execute(
                    "DELETE FROM proactive_notification_reconciliation WHERE reconciliation_id=?",
                    (result["reconciliation_id"],),
                )
        self.assertEqual(
            self.alert_store.notification_reconciliation_history(
                notification_id=claimed["notification_id"],
            )[0]["evidence_ref"],
            "provider-receipt-789",
        )

    def test_notification_reconciliation_chain_verifies_and_detects_tampering(self):
        created = datetime.now(timezone.utc) - timedelta(minutes=5)
        self.alert_store.observe(
            owner_id="private-owner", category="specialist_incident",
            subject="secret-agent:opened", message="private notification body",
            notifications_enabled=True, now=created,
        )
        claimed = self.alert_store.claim_notification(owner_id="private-owner", now=created)
        self.alert_store.reconcile_expired_notification(
            notification_id=claimed["notification_id"], actor_id="operator-123",
            decision="confirmed_delivered", evidence_ref="provider-receipt-789",
            now=datetime.now(timezone.utc),
        )
        integrity = self.alert_store.verify_notification_reconciliation_chain()
        self.assertTrue(integrity["valid"])
        self.assertEqual(integrity["verified_entries"], 1)
        with closing(self.alert_store._connect()) as db:
            db.execute("DROP TRIGGER trg_notification_reconciliation_chain_no_update")
            db.execute("""
                UPDATE proactive_notification_reconciliation_chain
                SET canonical_entry='{}' WHERE sequence=1
            """)
        integrity = self.alert_store.verify_notification_reconciliation_chain()
        self.assertFalse(integrity["valid"])
        self.assertEqual(integrity["failure"], "source_record_mismatch")

    def test_legacy_reconciliation_rows_are_backfilled_into_chain(self):
        reconciliation_id = str(uuid.uuid4())
        timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with closing(self.alert_store._connect()) as db:
            db.execute("""
                INSERT INTO proactive_notification_reconciliation
                    (reconciliation_id, notification_id, owner_id, actor_id,
                     decision, evidence_ref, decided_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (reconciliation_id, "a" * 64, "legacy-owner", "legacy-operator",
                  "confirmed_delivered", "legacy-provider-ref", timestamp))
        migrated = ProactiveAlertStore(self.alert_store.path)
        integrity = migrated.verify_notification_reconciliation_chain()
        self.assertTrue(integrity["valid"])
        self.assertEqual(integrity["verified_entries"], 1)

    def test_notification_reconciliation_chain_detects_hash_corruption(self):
        created = datetime.now(timezone.utc) - timedelta(minutes=5)
        self.alert_store.observe(
            owner_id="private-owner", category="specialist_incident",
            subject="secret-agent:opened", message="private notification body",
            notifications_enabled=True, now=created,
        )
        claimed = self.alert_store.claim_notification(owner_id="private-owner", now=created)
        self.alert_store.reconcile_expired_notification(
            notification_id=claimed["notification_id"], actor_id="operator-123",
            decision="confirmed_delivered", evidence_ref="provider-receipt-789",
            now=datetime.now(timezone.utc),
        )
        with closing(self.alert_store._connect()) as db:
            db.execute("DROP TRIGGER trg_notification_reconciliation_chain_no_update")
            db.execute("""
                UPDATE proactive_notification_reconciliation_chain
                SET entry_hash=? WHERE sequence=1
            """, ("f" * 64,))
        integrity = self.alert_store.verify_notification_reconciliation_chain()
        self.assertFalse(integrity["valid"])
        self.assertEqual(integrity["failure"], "entry_hash_mismatch")

    def test_signed_reconciliation_checkpoint_round_trip_and_tampering(self):
        key = b"yuki-test-checkpoint-signing-key-material-32-bytes-min"
        checkpoint = self.alert_store.create_notification_reconciliation_checkpoint(
            signing_key=key, key_id="test-key-v1",
            now=datetime(2026, 12, 7, 12, tzinfo=timezone.utc),
        )
        self.assertTrue(ProactiveAlertStore.verify_notification_reconciliation_checkpoint(
            checkpoint, signing_key=key,
        ))
        self.assertEqual(checkpoint["payload"]["sequence"], 0)
        altered = json.loads(json.dumps(checkpoint))
        altered["payload"]["head_hash"] = "f" * 64
        self.assertFalse(ProactiveAlertStore.verify_notification_reconciliation_checkpoint(
            altered, signing_key=key,
        ))
        self.assertFalse(ProactiveAlertStore.verify_notification_reconciliation_checkpoint(
            checkpoint, signing_key=b"z" * 48,
        ))
        with self.assertRaises(ValueError):
            self.alert_store.create_notification_reconciliation_checkpoint(
                signing_key=b"short", key_id="test-key-v1",
            )

    def test_checkpoint_verification_binds_signature_to_local_chain_prefix(self):
        key = b"yuki-test-checkpoint-signing-key-material-32-bytes-min"
        checkpoint = self.alert_store.create_notification_reconciliation_checkpoint(
            signing_key=key, key_id="test-key-v1",
        )
        verified = self.alert_store.verify_notification_reconciliation_checkpoint_against_store(
            checkpoint, signing_key=key,
        )
        self.assertTrue(verified["valid"])
        self.assertTrue(verified["checkpoint_is_current_head"])
        self.assertEqual(verified["checkpoint_sequence"], 0)

        ahead = {"payload": {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": "test-key-v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "sequence": 1, "head_hash": "a" * 64,
        }}
        canonical = json.dumps(ahead["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        ahead["signature"] = hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        result = self.alert_store.verify_notification_reconciliation_checkpoint_against_store(
            ahead, signing_key=key,
        )
        self.assertEqual(result["reason"], "checkpoint_ahead_of_local_chain")

        mismatched = {"payload": dict(checkpoint["payload"], head_hash="b" * 64)}
        canonical = json.dumps(mismatched["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        mismatched["signature"] = hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        result = self.alert_store.verify_notification_reconciliation_checkpoint_against_store(
            mismatched, signing_key=key,
        )
        self.assertEqual(result["reason"], "checkpoint_chain_prefix_mismatch")

    def test_checkpoint_creation_refuses_corrupt_reconciliation_chain(self):
        key = b"yuki-test-checkpoint-signing-key-material-32-bytes-min"
        created = datetime.now(timezone.utc) - timedelta(minutes=5)
        self.alert_store.observe(
            owner_id="private-owner", category="specialist_incident",
            subject="secret-agent:opened", message="private notification body",
            notifications_enabled=True, now=created,
        )
        claimed = self.alert_store.claim_notification(owner_id="private-owner", now=created)
        self.alert_store.reconcile_expired_notification(
            notification_id=claimed["notification_id"], actor_id="operator-123",
            decision="confirmed_delivered", evidence_ref="provider-receipt-789",
            now=datetime.now(timezone.utc),
        )
        with closing(self.alert_store._connect()) as db:
            db.execute("DROP TRIGGER trg_notification_reconciliation_chain_no_update")
            db.execute("""
                UPDATE proactive_notification_reconciliation_chain
                SET entry_hash=? WHERE sequence=1
            """, ("f" * 64,))
        with self.assertRaisesRegex(ValueError, "notification_reconciliation_chain_invalid"):
            self.alert_store.create_notification_reconciliation_checkpoint(
                signing_key=key, key_id="test-key-v1",
            )

    def test_concurrent_notification_reconciliation_has_one_winner(self):
        created = datetime.now(timezone.utc) - timedelta(minutes=5)
        self.alert_store.observe(
            owner_id="private-owner", category="specialist_incident",
            subject="secret-agent:opened", message="private notification body",
            notifications_enabled=True, now=created,
        )
        claimed = self.alert_store.claim_notification(owner_id="private-owner", now=created)

        def decide(actor):
            try:
                return self.alert_store.reconcile_expired_notification(
                    notification_id=claimed["notification_id"], actor_id=actor,
                    decision="confirmed_delivered", evidence_ref="provider-receipt-789",
                    now=datetime.now(timezone.utc),
                )
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(decide, ("operator-a", "operator-b")))
        self.assertEqual(sum(isinstance(item, dict) for item in results), 1)
        self.assertEqual(len(self.alert_store.notification_reconciliation_history(
            notification_id=claimed["notification_id"],
        )), 1)
        self.assertTrue(self.alert_store.verify_notification_reconciliation_chain()["valid"])

    def test_signed_checkpoint_export_is_admin_only_and_host_configured(self):
        path = "/v1/specialist-tool-audit/notification-reconciliation/checkpoint"
        self.assertEqual(self.request("POST", path, token="admin")[0], 503)
        self.assertEqual(self.request("POST", path, token="operator")[0], 403)
        self.app = AuthenticatedSpecialistToolAuditAPI(
            None, FakeAuth(), self.store, self.alert_store,
            reconciliation_checkpoint_signing_key=b"yuki-test-checkpoint-signing-key-material-32-bytes-min",
            reconciliation_checkpoint_key_id="test-key-v1",
        )
        status, result = self.request("POST", path, token="admin")
        self.assertEqual(status, 200)
        checkpoint = result["checkpoint"]
        self.assertEqual(checkpoint["payload"]["key_id"], "test-key-v1")
        self.assertTrue(ProactiveAlertStore.verify_notification_reconciliation_checkpoint(
            checkpoint,
            signing_key=b"yuki-test-checkpoint-signing-key-material-32-bytes-min",
        ))
        self.assertEqual(self.request("GET", path, token="admin")[0], 405)


    def test_checkpoint_archive_endpoint_is_admin_only_and_host_configured(self):
        path = "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/archive"
        self.assertEqual(self.request("POST", path, token="admin")[0], 503)
        self.assertEqual(self.request("POST", path, token="operator")[0], 403)
        self.assertEqual(self.request("GET", path, token="admin")[0], 405)
        self.assertEqual(self.request("POST", path, token="admin", query=b"retention=1")[0], 400)

        class MemoryArchive:
            supports_immutable_retention = True

            def __init__(self):
                self.objects = {}

            def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
                if object_key in self.objects:
                    raise ValueError("object_already_exists")
                version_id = "immutable-version-1"
                self.objects[object_key] = (version_id, content, retention_until)
                return {
                    "object_key": object_key, "version_id": version_id,
                    "content_sha256": content_sha256,
                    "retention_until": retention_until.isoformat(),
                    "archived_at": datetime.now(timezone.utc).isoformat(),
                }

            def get(self, *, object_key, version_id):
                stored_version, content, _ = self.objects[object_key]
                if stored_version != version_id:
                    raise ValueError("version_not_found")
                return content

        key = b"yuki-test-checkpoint-signing-key-material-32-bytes-min"
        archiver = NotificationReconciliationCheckpointArchiver(
            store=self.alert_store, archive=MemoryArchive(),
            signing_key=key, key_id="test-key-v1", retention_days=30,
        )
        self.app = AuthenticatedSpecialistToolAuditAPI(
            None, FakeAuth(), self.store, self.alert_store,
            reconciliation_checkpoint_signing_key=key,
            reconciliation_checkpoint_key_id="test-key-v1",
            checkpoint_archiver=archiver,
        )
        status, result = self.request("POST", path, token="admin")
        self.assertEqual(status, 201)
        receipt = result["archive_receipt"]
        self.assertEqual(receipt["verification"], "readback_and_local_prefix_verified")
        self.assertEqual(receipt["checkpoint_sequence"], 0)
        self.assertNotIn("signing_key", json.dumps(receipt))
        self.assertEqual(self.request("POST", path, token="operator")[0], 403)


    def test_checkpoint_restore_verification_endpoint_is_admin_only(self):
        path = "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/verify"
        self.assertEqual(self.request("POST", path, token="operator", body=b"{}")[0], 403)
        self.assertEqual(self.request("GET", path, token="admin")[0], 405)
        self.assertEqual(self.request("POST", path, token="admin", query=b"debug=1", body=b"{}")[0], 400)
        self.assertEqual(self.request("POST", path, token="admin", body=b"{}")[0], 503)

        class MemoryArchive:
            supports_immutable_retention = True
            def __init__(self):
                self.objects = {}
            def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
                self.objects[object_key] = ("v1", content)
                return {
                    "object_key": object_key, "version_id": "v1",
                    "content_sha256": content_sha256,
                    "retention_until": retention_until.isoformat(),
                    "archived_at": datetime.now(timezone.utc).isoformat(),
                }
            def get(self, *, object_key, version_id):
                version, content = self.objects[object_key]
                if version != version_id:
                    raise ValueError("version_not_found")
                return content

        key = b"yuki-test-checkpoint-signing-key-material-32-bytes-min"
        archiver = NotificationReconciliationCheckpointArchiver(
            store=self.alert_store, archive=MemoryArchive(),
            signing_key=key, key_id="test-key-v1", retention_days=30,
        )
        self.app = AuthenticatedSpecialistToolAuditAPI(
            None, FakeAuth(), self.store, self.alert_store,
            reconciliation_checkpoint_signing_key=key,
            reconciliation_checkpoint_key_id="test-key-v1",
            checkpoint_archiver=archiver,
        )
        receipt = archiver.archive_checkpoint()
        status, response = self.request("POST", path, token="admin", body=json.dumps(receipt).encode())
        self.assertEqual(status, 200)
        self.assertTrue(response["verification"]["valid"])
        self.assertEqual(response["verification"]["checkpoint_sequence"], 0)
        self.assertNotIn("signing_key", json.dumps(response))

        assess_path = "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/assess"
        self.assertEqual(self.request("POST", assess_path, token="operator",
                                      body=json.dumps({"receipts": [receipt]}).encode())[0], 403)
        status, assessment = self.request(
            "POST", assess_path, token="admin",
            body=json.dumps({"receipts": [receipt]}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            assessment["recovery_assessment"]["recommendation"],
            "candidate_matches_current_local_head",
        )
        self.assertFalse(assessment["recovery_assessment"]["automatic_restore_performed"])
        self.assertEqual(
            self.request("POST", assess_path, token="admin", body=b'{"receipts": []}')[0], 400,
        )

    def test_checkpoint_recovery_review_requires_admin_and_records_read_only_decision(self):
        class MemoryArchive:
            supports_immutable_retention = True
            def __init__(self):
                self.objects = {}
            def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
                self.objects[object_key] = ("v1", content)
                return {
                    "object_key": object_key, "version_id": "v1",
                    "content_sha256": content_sha256,
                    "retention_until": retention_until.isoformat(),
                    "archived_at": datetime.now(timezone.utc).isoformat(),
                }
            def get(self, *, object_key, version_id):
                version, content = self.objects[object_key]
                if version != version_id:
                    raise ValueError("version_not_found")
                return content

        key = b"yuki-test-checkpoint-signing-key-material-32-bytes-min"
        archiver = NotificationReconciliationCheckpointArchiver(
            store=self.alert_store, archive=MemoryArchive(),
            signing_key=key, key_id="test-key-v1",
        )
        self.app = AuthenticatedSpecialistToolAuditAPI(
            None, FakeAuth(), self.store, self.alert_store,
            reconciliation_checkpoint_signing_key=key,
            reconciliation_checkpoint_key_id="test-key-v1",
            checkpoint_archiver=archiver,
        )
        receipt = archiver.archive_checkpoint()
        path = "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/reviews"
        body = json.dumps({
            "receipts": [receipt], "decision": "approved_for_manual_recovery",
            "evidence_ref": "incident/REC-2001",
        }).encode()
        self.assertEqual(self.request("POST", path, token="operator", body=body)[0], 403)
        status, result = self.request("POST", path, token="admin", body=body)
        self.assertEqual(status, 201)
        review = result["recovery_review"]
        self.assertEqual(review["actor_id"], "operator-123")
        self.assertFalse(review["automatic_restore_performed"])
        status, history = self.request("GET", path, token="admin")
        self.assertEqual(status, 200)
        self.assertEqual(len(history["reviews"]), 1)
        self.assertEqual(history["reviews"][0]["review_id"], review["review_id"])
        self.assertEqual(self.request("POST", path, token="admin", query=b"debug=1", body=body)[0], 400)
        self.assertEqual(self.request("GET", path, token="operator")[0], 403)

    def test_checkpoint_recovery_gate_requires_signed_evidence_and_independent_admin(self):
        class MemoryArchive:
            supports_immutable_retention = True
            def __init__(self):
                self.objects = {}
            def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
                self.objects[object_key] = ("v1", content, retention_until.isoformat())
                return {
                    "object_key": object_key, "version_id": "v1",
                    "content_sha256": content_sha256,
                    "retention_until": retention_until.isoformat(),
                    "archived_at": datetime.now(timezone.utc).isoformat(),
                }
            def get(self, *, object_key, version_id):
                version, content, retention = self.objects[object_key]
                if version != version_id:
                    raise ValueError("version_not_found")
                return content
            def get_retention_until(self, *, object_key, version_id):
                version, content, retention = self.objects[object_key]
                if version != version_id:
                    raise ValueError("version_not_found")
                return retention

        key = b"yuki-test-checkpoint-signing-key-material-32-bytes-min"
        archiver = NotificationReconciliationCheckpointArchiver(
            store=self.alert_store, archive=MemoryArchive(),
            signing_key=key, key_id="test-key-v1",
        )
        rehearsal_archive = MemoryArchive()
        verifier = RecoveryRehearsalEvidenceVerifier(
            archive=rehearsal_archive, signing_keys={"rehearsal-v1": key},
        )
        self.app = AuthenticatedSpecialistToolAuditAPI(
            None, FakeAuth(), self.store, self.alert_store,
            reconciliation_checkpoint_signing_key=key,
            reconciliation_checkpoint_key_id="test-key-v1",
            checkpoint_archiver=archiver,
            recovery_rehearsal_verifier=verifier,
        )
        checkpoint_receipt = archiver.archive_checkpoint()
        assessment = archiver.assess_recovery_candidates([checkpoint_receipt])
        review = self.alert_store.record_checkpoint_recovery_review(
            actor_id="operator-123", decision="approved_for_manual_recovery",
            evidence_ref="incident/REC-4001", assessment=assessment,
        )
        now = datetime.now(timezone.utc)
        payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": "rehearsal-v1",
            "run_id": "run-REC-4001", "review_id": review["review_id"],
            "candidate_sequence": review["candidate_sequence"],
            "candidate_head_hash": review["candidate_head_hash"],
            "assessment_sha256": review["assessment_sha256"],
            "backup_verification_ref": "backup/verified-4001",
            "backup_verification_sha256": "e" * 64,
            "isolated_environment_ref": "environment/isolated-4001",
            "started_at": (now - timedelta(minutes=5)).isoformat(),
            "completed_at": (now - timedelta(minutes=1)).isoformat(),
            "result": "PASS", "validation_sha256": "c" * 64,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        signature = hmac.new(key, canonical, hashlib.sha256).hexdigest()
        raw = json.dumps({"payload": payload, "signature": signature}, sort_keys=True, separators=(",", ":")).encode()
        object_key = "yuki/recovery-rehearsals/run-REC-4001/evidence.json"
        retention_until = (now + timedelta(days=90)).isoformat()
        rehearsal_archive.objects[object_key] = ("rehearsal-v1", raw, retention_until)
        evidence_receipt = {
            "object_key": object_key, "version_id": "rehearsal-v1",
            "content_sha256": hashlib.sha256(raw).hexdigest(),
            "retention_until": retention_until,
        }
        path = "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/gates"
        body = json.dumps({
            "review_id": review["review_id"], "evidence_receipt": evidence_receipt,
        }).encode()
        status, result = self.request("POST", path, token="approver", body=body)
        self.assertEqual(status, 201)
        gate = result["recovery_gate"]
        self.assertEqual(gate["approver_id"], "operator-456")
        self.assertEqual(gate["rehearsal_run_id"], "run-REC-4001")
        self.assertTrue(gate["manual_recovery_authorized"])
        self.assertFalse(gate["automatic_restore_performed"])
        status, history = self.request("GET", path, token="admin")
        self.assertEqual(status, 200)
        self.assertEqual(len(history["recovery_gates"]), 1)
        self.assertEqual(history["recovery_gates"][0]["gate_id"], gate["gate_id"])
        self.assertEqual(self.request("GET", path, token="operator")[0], 403)
        duplicate_status, _ = self.request("POST", path, token="approver", body=body)
        self.assertEqual(duplicate_status, 409)

    def test_recovery_rehearsal_endpoint_requires_admin_and_runs_configured_adapters(self):
        class Archive:
            supports_immutable_retention = True
            def __init__(self):
                self.objects = {}
            def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
                self.objects[object_key] = ("v1", content, retention_until)
                return {"object_key": object_key, "version_id": "v1",
                        "content_sha256": content_sha256, "retention_until": retention_until.isoformat()}
            def get(self, *, object_key, version_id):
                version, content, _ = self.objects[object_key]
                if version != version_id:
                    raise ValueError("version_not_found")
                return content
            def get_retention_until(self, *, object_key, version_id):
                version, _, retention = self.objects[object_key]
                if version != version_id:
                    raise ValueError("version_not_found")
                return retention

        now = datetime.now(timezone.utc)
        class Backup:
            def verify_backup(self, *, review):
                return BackupVerificationResult(True, "backup/verified-api", "a" * 64, now - timedelta(minutes=1), True)
        class Runner:
            def run_rehearsal(self, *, review, backup):
                completed = datetime.now(timezone.utc)
                return IsolatedRehearsalResult(
                    True, "environment/isolated-api", "c" * 64,
                    completed - timedelta(seconds=1), completed,
                    isolation_attested=True, production_mutation_performed=False,
                    provider_delivery_attempted=False,
                )

        assessment = {
            "read_only": True, "automatic_restore_performed": False,
            "recommendation": "candidate_verified_but_local_history_is_missing",
            "candidate": {"signature_verified": True, "checkpoint_sequence": 5,
                          "checkpoint_head_hash": "b" * 64},
        }
        review = self.alert_store.record_checkpoint_recovery_review(
            actor_id="operator-123", decision="approved_for_manual_recovery",
            evidence_ref="incident/REC-5001", assessment=assessment, now=now,
        )
        producer = RecoveryRehearsalEvidenceProducer(
            backup_verifier=Backup(), rehearsal_runner=Runner(), archive=Archive(),
            signing_key=b"api-rehearsal-producer-key-material-32-bytes",
            key_id="api-rehearsal-v1",
        )
        self.app = AuthenticatedSpecialistToolAuditAPI(
            None, FakeAuth(), self.store, self.alert_store,
            recovery_rehearsal_producer=producer,
        )
        path = "/v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/rehearsals"
        body = json.dumps({"review_id": review["review_id"]}).encode()
        self.assertEqual(self.request("POST", path, token="operator", body=body)[0], 403)
        status, result = self.request("POST", path, token="admin", body=body)
        self.assertEqual(status, 201)
        evidence = result["rehearsal_evidence"]
        self.assertEqual(evidence["review_id"], review["review_id"])
        self.assertEqual(set(evidence["receipt"]), {"object_key", "version_id", "content_sha256", "retention_until"})
        self.assertEqual(self.request("GET", path, token="admin")[0], 405)

    def test_notification_reconciliation_integrity_endpoint_is_admin_only(self):
        path = "/v1/specialist-tool-audit/notification-reconciliation/integrity"
        status, result = self.request("GET", path, token="admin")
        self.assertEqual(status, 200)
        self.assertTrue(result["integrity"]["valid"])
        self.assertEqual(result["integrity"]["verified_entries"], 0)
        self.assertEqual(self.request("GET", path, token="operator")[0], 403)
        self.assertEqual(self.request("POST", path, token="admin")[0], 405)
        self.assertEqual(self.request("GET", path, token="admin", query=b"limit=1")[0], 400)

    def test_authentication_permissions_and_read_only_methods(self):
        self.assertEqual(self.request("GET", "/v1/specialist-tool-audit", token="bad")[0], 401)
        self.assertEqual(self.request("GET", "/v1/specialist-tool-audit", token="user")[0], 403)
        self.assertEqual(self.request("POST", "/v1/specialist-tool-audit")[0], 405)

    def test_invalid_filters_and_unknown_routes(self):
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", query=b"agent_id=bad%2Fid",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", query=b"limit=201",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/unknown",
        )[0], 404)


if __name__ == "__main__":
    unittest.main()
