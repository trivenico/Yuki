from datetime import datetime, timezone
import tempfile
from pathlib import Path

from core.proactive_alerts import ProactiveAlertStore


def test_alert_acknowledgement_is_idempotent_and_owner_scoped():
    with tempfile.TemporaryDirectory() as directory:
        store = ProactiveAlertStore(Path(directory) / "alerts.sqlite")
        now = datetime(2026, 12, 7, 10, tzinfo=timezone.utc)
        observed = store.observe(
            owner_id="operator-a", category="provider_circuit_open",
            subject="provider-a", message="Provider circuit is open.",
            notifications_enabled=False, now=now,
        )
        fingerprint = observed["fingerprint"]
        assert observed["notification_due"] is False
        assert store.acknowledge(
            owner_id="operator-b", actor_id="operator-b",
            fingerprint=fingerprint, now=now,
        ) is None
        first = store.acknowledge(
            owner_id="operator-a", actor_id="operator-a",
            fingerprint=fingerprint, now=now,
        )
        assert first["acknowledged_by"] == "operator-a"
        assert first["acknowledged_at"] == now.isoformat(timespec="seconds")
        later = datetime(2026, 12, 7, 11, tzinfo=timezone.utc)
        second = store.acknowledge(
            owner_id="operator-a", actor_id="operator-other",
            fingerprint=fingerprint, now=later,
        )
        assert second["acknowledged_by"] == "operator-a"
        assert second["acknowledged_at"] == now.isoformat(timespec="seconds")
        history = store.recent(owner_id="operator-a")
        assert history[0]["fingerprint"] == fingerprint
        assert history[0]["acknowledged_by"] == "operator-a"
        assert store.recent(owner_id="operator-b") == []


def test_existing_alert_schema_is_migrated_for_acknowledgements():
    import sqlite3

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "legacy.sqlite"
        db = sqlite3.connect(path)
        db.execute("""
            CREATE TABLE proactive_alerts (
                owner_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                category TEXT NOT NULL, subject TEXT NOT NULL, message TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
                last_notified TEXT, occurrence_count INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(owner_id, fingerprint)
            )
        """)
        db.commit()
        db.close()
        store = ProactiveAlertStore(path)
        columns = {row[1] for row in sqlite3.connect(path).execute(
            "PRAGMA table_info(proactive_alerts)"
        )}
        assert {"acknowledged_at", "acknowledged_by"} <= columns
        observed = store.observe(
            owner_id="operator-a", category="provider_probe_stale",
            subject="provider-a", message="Probe is stale.",
            notifications_enabled=False,
        )
        assert store.acknowledge(
            owner_id="operator-a", actor_id="operator-a",
            fingerprint=observed["fingerprint"],
        ) is not None
