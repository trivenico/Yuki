import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
import sqlite3

from automation.provider_health import ProviderHealthStore


class ProviderHealthStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ProviderHealthStore(
            str(Path(self.tmp.name) / "provider.sqlite3"),
            failure_threshold=2, cooldown_seconds=5, probe_ttl_seconds=30,
        )

    def test_provider_requires_fresh_positive_probe(self):
        self.assertFalse(self.store.provider_available("local"))
        self.store.record_probe(provider_id="local", available=True)
        self.assertTrue(self.store.provider_available("local"))
        with sqlite3.connect(self.store.database_path) as db:
            old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            db.execute("UPDATE provider_health SET probed_at=?", (old,))
        self.assertFalse(self.store.provider_available("local"))

    def test_consecutive_failures_open_circuit_and_successful_probe_closes(self):
        self.store.record_probe(provider_id="cloud", available=True)
        self.store.record_outcome(provider_id="cloud", agent_id="research",
                                  succeeded=False, latency_ms=50, error_code="provider_timeout")
        self.assertTrue(self.store.provider_available("cloud"))
        self.store.record_outcome(provider_id="cloud", agent_id="research",
                                  succeeded=False, latency_ms=70, error_code="provider_timeout")
        row = self.store.snapshot()[0]
        self.assertEqual(row["circuit_state"], "open")
        self.assertFalse(row["available"])
        # A successful task outcome is not an explicit dependency probe and
        # cannot close an already-open circuit.
        self.store.record_outcome(provider_id="cloud", agent_id="research",
                                  succeeded=True, latency_ms=30)
        self.assertFalse(self.store.provider_available("cloud"))
        self.store.record_probe(provider_id="cloud", available=True)
        self.assertTrue(self.store.provider_available("cloud"))
        self.assertEqual(self.store.snapshot()[0]["consecutive_failures"], 0)

    def test_open_circuit_moves_to_half_open_after_cooldown(self):
        self.store.record_probe(provider_id="cloud", available=False)
        with sqlite3.connect(self.store.database_path) as db:
            old = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
            db.execute("UPDATE provider_health SET circuit_opened_at=?", (old,))
        row = self.store.snapshot()[0]
        self.assertEqual(row["circuit_state"], "half_open")
        self.assertFalse(row["available"])

    def test_failure_after_cooldown_reopens_circuit_with_new_cooldown(self):
        self.store.record_probe(provider_id="cloud", available=False)
        with sqlite3.connect(self.store.database_path) as db:
            old = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
            db.execute("UPDATE provider_health SET circuit_opened_at=?", (old,))
        self.assertEqual(self.store.snapshot()[0]["circuit_state"], "half_open")
        self.store.record_outcome(provider_id="cloud", agent_id="research",
                                  succeeded=False, latency_ms=100, error_code="provider_timeout")
        self.assertEqual(self.store.snapshot()[0]["circuit_state"], "open")

    def test_outcome_metrics_are_bounded_and_aggregated(self):
        self.store.record_probe(provider_id="local", available=True)
        self.store.record_outcome(provider_id="local", agent_id="research",
                                  succeeded=True, latency_ms=20)
        self.store.record_outcome(provider_id="local", agent_id="research",
                                  succeeded=True, latency_ms=40)
        self.store.record_outcome(provider_id="local", agent_id="writer",
                                  succeeded=False, latency_ms=80, error_code="task_failed")
        row = self.store.snapshot()[0]
        self.assertEqual(row["outcome_count"], 3)
        self.assertAlmostEqual(row["success_rate"], 2 / 3)
        self.assertEqual(row["median_latency_ms"], 40)
        metrics = self.store.agent_metrics("research")
        self.assertEqual(metrics["outcome_count"], 2)
        self.assertEqual(metrics["success_rate"], 1.0)
        self.assertEqual(metrics["median_latency_ms"], 30)

    def test_probe_and_outcomes_persist_across_store_reopen(self):
        self.store.record_probe(provider_id="persistent", available=True)
        self.store.record_outcome(
            provider_id="persistent", agent_id="research",
            succeeded=True, latency_ms=12.5,
        )
        reopened = ProviderHealthStore(self.store.database_path)
        snapshot = next(
            item for item in reopened.snapshot()
            if item["provider_id"] == "persistent"
        )
        self.assertTrue(snapshot["available"])
        self.assertEqual(snapshot["outcome_count"], 1)
        self.assertEqual(snapshot["success_rate"], 1.0)
        self.assertTrue(reopened.provider_available("persistent"))

    def test_agent_metrics_exposes_latest_bounded_error_code(self):
        self.store.record_probe(provider_id="local", available=True)
        self.store.record_outcome(
            provider_id="local", agent_id="research",
            succeeded=False, latency_ms=12, error_code="provider_unavailable",
        )
        metrics = self.store.agent_metrics("research")
        self.assertEqual(metrics["last_error_code"], "provider_unavailable")
        self.store.record_outcome(
            provider_id="local", agent_id="research",
            succeeded=True, latency_ms=10,
        )
        self.assertIsNone(self.store.agent_metrics("research")["last_error_code"])

    def test_rejects_invalid_metrics_and_provider_ids(self):
        with self.assertRaises(ValueError):
            self.store.record_probe(provider_id="../bad", available=True)
        with self.assertRaises(ValueError):
            self.store.record_outcome(provider_id="local", agent_id="research",
                                      succeeded=True, latency_ms=float("nan"))
        with self.assertRaises(ValueError):
            self.store.record_outcome(provider_id="local", agent_id="research",
                                      succeeded=True, latency_ms=10, error_code="bad")

    def test_private_database_permissions_on_posix(self):
        import os
        if os.name == "posix":
            self.assertEqual(Path(self.store.database_path).stat().st_mode & 0o777, 0o600)

    def test_database_connections_are_closed_after_each_operation(self):
        import unittest.mock
        real_connect = sqlite3.connect
        opened = []

        class TrackingConnection:
            def __init__(self, connection):
                self.connection = connection
                self.closed = False
                opened.append(self)
            def __getattr__(self, name):
                return getattr(self.connection, name)
            def close(self):
                self.closed = True
                self.connection.close()

        def tracking_connect(*args, **kwargs):
            return TrackingConnection(real_connect(*args, **kwargs))

        with unittest.mock.patch("automation.provider_health.sqlite3.connect", side_effect=tracking_connect):
            self.store.snapshot()
            self.store.agent_metrics("research")
        self.assertTrue(opened)
        self.assertTrue(all(connection.closed for connection in opened))

    def test_malformed_probe_timestamp_fails_closed(self):
        self.store.record_probe(provider_id="local", available=True)
        with sqlite3.connect(self.store.database_path) as db:
            db.execute("UPDATE provider_health SET probed_at='not-a-timestamp'")
        self.assertFalse(self.store.provider_available("local"))
