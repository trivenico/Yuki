import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core.proactive_alerts import ProactiveAlertStore


class ProactiveAlertAcknowledgementTests(unittest.TestCase):
    def test_acknowledgement_is_idempotent_and_owner_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProactiveAlertStore(Path(directory) / "alerts.sqlite")
            now = datetime(2026, 12, 7, 10, tzinfo=timezone.utc)
            observed = store.observe(
                owner_id="operator-a", category="provider_circuit_open",
                subject="provider-a", message="Provider circuit is open.",
                notifications_enabled=False, now=now,
            )
            fingerprint = observed["fingerprint"]
            self.assertFalse(observed["notification_due"])
            self.assertIsNone(store.acknowledge(
                owner_id="operator-b", actor_id="operator-b",
                fingerprint=fingerprint, now=now,
            ))
            first = store.acknowledge(
                owner_id="operator-a", actor_id="operator-a",
                fingerprint=fingerprint, now=now,
            )
            self.assertEqual(first["acknowledged_by"], "operator-a")
            self.assertEqual(first["acknowledged_at"], now.isoformat(timespec="seconds"))
            later = datetime(2026, 12, 7, 11, tzinfo=timezone.utc)
            second = store.acknowledge(
                owner_id="operator-a", actor_id="operator-other",
                fingerprint=fingerprint, now=later,
            )
            self.assertEqual(second["acknowledged_by"], "operator-a")
            self.assertEqual(second["acknowledged_at"], now.isoformat(timespec="seconds"))
            history = store.recent(owner_id="operator-a")
            self.assertEqual(history[0]["fingerprint"], fingerprint)
            self.assertEqual(history[0]["acknowledged_by"], "operator-a")
            self.assertEqual(store.recent(owner_id="operator-b"), [])

    def test_existing_notification_outbox_schema_gets_retry_schedule_column(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy-outbox.sqlite"
            with sqlite3.connect(path) as db:
                db.execute("""
                    CREATE TABLE proactive_notification_outbox (
                        notification_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                        fingerprint TEXT NOT NULL, category TEXT NOT NULL,
                        subject TEXT NOT NULL, message TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        status TEXT NOT NULL CHECK(status IN ('pending','claimed','delivered','failed')),
                        attempts INTEGER NOT NULL DEFAULT 0, lease_token_hash TEXT,
                        lease_expires_at TEXT, delivered_at TEXT, last_error_type TEXT
                    )
                """)
            ProactiveAlertStore(path)
            with sqlite3.connect(path) as db:
                columns = {
                    row[1] for row in db.execute(
                        "PRAGMA table_info(proactive_notification_outbox)"
                    )
                }
            self.assertIn("next_attempt_at", columns)

    def test_existing_alert_schema_is_migrated_for_acknowledgements(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite"
            with sqlite3.connect(path) as db:
                db.execute("""
                    CREATE TABLE proactive_alerts (
                        owner_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                        category TEXT NOT NULL, subject TEXT NOT NULL, message TEXT NOT NULL,
                        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                        last_notified TEXT, occurrence_count INTEGER NOT NULL DEFAULT 1,
                        PRIMARY KEY(owner_id, fingerprint)
                    )
                """)
            store = ProactiveAlertStore(path)
            with sqlite3.connect(path) as db:
                columns = {row[1] for row in db.execute("PRAGMA table_info(proactive_alerts)")}
            self.assertTrue({"acknowledged_at", "acknowledged_by"} <= columns)
            observed = store.observe(
                owner_id="operator-a", category="provider_probe_stale",
                subject="provider-a", message="Probe is stale.",
                notifications_enabled=False,
            )
            self.assertIsNotNone(store.acknowledge(
                owner_id="operator-a", actor_id="operator-a",
                fingerprint=observed["fingerprint"],
            ))



    def test_incident_event_enqueue_reports_insert_and_deduplication(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProactiveAlertStore(Path(directory) / "alerts.sqlite")
            event = {
                "event_id": "incident-event-1",
                "agent_id": "research-specialist",
                "transition": "opened",
                "severity": "degradation",
            }
            first = store.enqueue_incident_event(
                owner_id="operator-a", event=event,
                now=datetime(2026, 12, 8, 10, tzinfo=timezone.utc),
            )
            duplicate = store.enqueue_incident_event(
                owner_id="operator-a", event=event,
                now=datetime(2026, 12, 8, 10, 1, tzinfo=timezone.utc),
            )
            other_owner = store.enqueue_incident_event(
                owner_id="operator-b", event=event,
                now=datetime(2026, 12, 8, 10, 2, tzinfo=timezone.utc),
            )
            self.assertIs(first, True)
            self.assertIs(duplicate, False)
            self.assertIs(other_owner, True)



if __name__ == "__main__":
    unittest.main()
