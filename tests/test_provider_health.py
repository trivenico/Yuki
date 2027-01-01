from contextlib import closing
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
        with closing(sqlite3.connect(self.store.database_path)) as db:
            old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            db.execute("UPDATE provider_health SET probed_at=?", (old,))
            db.commit()
        self.assertFalse(self.store.provider_available("local"))

    def test_corrupt_or_timezone_naive_probe_timestamp_fails_closed(self):
        self.store.record_probe(provider_id="cloud", available=True)
        with closing(sqlite3.connect(self.store.database_path)) as db:
            db.execute("UPDATE provider_health SET probed_at=?", ("not-a-timestamp",))
            db.commit()
        row = self.store.snapshot()[0]
        self.assertFalse(row["probe_fresh"])
        self.assertFalse(row["available"])

        with closing(sqlite3.connect(self.store.database_path)) as db:
            db.execute("UPDATE provider_health SET probed_at=?", ("2026-01-01T00:00:00",))
            db.commit()
        row = self.store.snapshot()[0]
        self.assertFalse(row["probe_fresh"])
        self.assertFalse(row["available"])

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
        with closing(sqlite3.connect(self.store.database_path)) as db:
            old = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
            db.execute("UPDATE provider_health SET circuit_opened_at=?", (old,))
            db.commit()
        row = self.store.snapshot()[0]
        self.assertEqual(row["circuit_state"], "half_open")
        self.assertFalse(row["available"])

    def test_failure_after_cooldown_reopens_circuit_with_new_cooldown(self):
        self.store.record_probe(provider_id="cloud", available=False)
        with closing(sqlite3.connect(self.store.database_path)) as db:
            old = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
            db.execute("UPDATE provider_health SET circuit_opened_at=?", (old,))
            db.commit()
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

    def test_rejects_invalid_metrics_and_provider_ids(self):
        with self.assertRaises(ValueError):
            self.store.record_probe(provider_id="../bad", available=True)
        with self.assertRaises(ValueError):
            self.store.record_outcome(provider_id="local", agent_id="research",
                                      succeeded=True, latency_ms=float("nan"))
        with self.assertRaises(ValueError):
            self.store.record_outcome(provider_id="local", agent_id="research",
                                      succeeded=True, latency_ms=10, error_code="bad")

    def test_store_releases_database_handles_after_each_operation(self):
        self.store.record_probe(provider_id="local", available=True)
        self.store.provider_available("local")
        self.store.agent_metrics("research")
        database = Path(self.store.database_path)
        renamed = database.with_name("provider-renamed.sqlite3")
        # Windows refuses to rename a file while SQLite still holds an open
        # connection. This also guards deterministic cleanup on POSIX.
        database.rename(renamed)
        self.assertTrue(renamed.is_file())

    def test_store_closes_connection_when_database_operation_fails(self):
        with self.assertRaises(sqlite3.OperationalError):
            with self.store._connect() as db:
                db.execute("SELECT * FROM table_that_does_not_exist")
        database = Path(self.store.database_path)
        renamed = database.with_name("provider-after-error.sqlite3")
        database.rename(renamed)
        self.assertTrue(renamed.is_file())

    def test_private_database_permissions_on_posix(self):
        import os
        if os.name == "posix":
            self.assertEqual(Path(self.store.database_path).stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
