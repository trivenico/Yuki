from contextlib import closing
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from automation.agent_health import AgentHealthStore


class AgentHealthStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "health.sqlite3")
        self.store = AgentHealthStore(self.path)

    def test_heartbeat_and_aggregation_across_workers(self):
        self.store.heartbeat(worker_id="worker-a", agent_ids=("research", "writer"), status="running")
        self.store.heartbeat(worker_id="worker-b", agent_ids=("research",), status="degraded",
                             last_error_code="provider_unavailable")
        rows = {row["agent_id"]: row for row in self.store.snapshot()}
        self.assertEqual(rows["research"]["status"], "healthy")
        self.assertEqual(rows["research"]["active_workers"], 1)
        self.assertEqual(rows["writer"]["status"], "healthy")
        self.assertIsNone(rows["writer"]["last_error_code"])

    def test_degraded_and_stale_detection(self):
        self.store.heartbeat(worker_id="worker-a", agent_ids=("research",), status="degraded",
                             last_error_code="worker_cycle_failed")
        with closing(sqlite3.connect(self.path)) as db, db:
            old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            db.execute("UPDATE specialist_agent_heartbeats SET last_seen_at=?", (old,))
        row = self.store.snapshot(stale_after_seconds=5)[0]
        self.assertEqual(row["status"], "stale")
        self.assertEqual(row["active_workers"], 0)

    def test_agent_snapshot_rejects_timezone_without_utc_offset(self):
        from datetime import tzinfo

        class MissingOffset(tzinfo):
            def utcoffset(self, _dt):
                return None

        invalid_time = datetime(2027, 1, 2, 12, tzinfo=MissingOffset())
        with self.assertRaisesRegex(ValueError, "snapshot_time_must_be_timezone_aware"):
            self.store.snapshot(now=invalid_time)

    def test_rejects_unbounded_or_invalid_heartbeat_data(self):
        with self.assertRaises(ValueError):
            self.store.heartbeat(worker_id="worker-a", agent_ids=("../bad",), status="running")
        with self.assertRaises(ValueError):
            self.store.heartbeat(worker_id="worker-a", agent_ids=("research",), status="unknown")
        with self.assertRaises(ValueError):
            self.store.snapshot(stale_after_seconds=1)

    def test_rejects_unhashable_ids_unbounded_iterables_and_invalid_status_types(self):
        with self.assertRaises(ValueError):
            self.store.heartbeat(worker_id="worker-a", agent_ids=({"bad": "id"},), status="running")
        with self.assertRaises(ValueError):
            self.store.heartbeat(worker_id="worker-a", agent_ids=(), status="running")
        with self.assertRaises(ValueError):
            self.store.heartbeat(worker_id="worker-a", agent_ids=(f"agent-{i}" for i in range(257)), status="running")
        with self.assertRaises(ValueError):
            self.store.heartbeat(worker_id="worker-a", agent_ids=("research",), status=["running"])

    def test_future_heartbeat_is_not_treated_as_fresh(self):
        self.store.heartbeat(worker_id="worker-a", agent_ids=("research",), status="running")
        future = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE specialist_agent_heartbeats SET last_seen_at=?", (future,))
        row = self.store.snapshot(stale_after_seconds=5)[0]
        self.assertEqual(row["status"], "stale")
        self.assertEqual(row["active_workers"], 0)

    def test_accepts_full_yuki_specialist_catalog_size(self):
        ids = tuple(f"agent-{index}" for index in range(100))
        self.store.heartbeat(worker_id="worker-large", agent_ids=ids, status="running")
        rows = {row["agent_id"]: row for row in self.store.snapshot()}
        self.assertEqual(len(rows), 100)
        self.assertEqual(rows["agent-99"]["status"], "healthy")

    def test_private_database_permissions_on_posix(self):
        import os
        if os.name == "posix":
            self.assertEqual(Path(self.path).stat().st_mode & 0o777, 0o600)


    def test_worker_snapshot_projects_one_redacted_row_per_worker(self):
        self.store.heartbeat(
            worker_id="worker-a", agent_ids=("research", "writer"), status="running"
        )
        self.store.heartbeat(
            worker_id="worker-b", agent_ids=("research", "planner"), status="degraded",
            last_error_code="provider_unavailable",
        )
        # Capture the observation clock after publishing heartbeats. A clock
        # sampled beforehand makes valid new records appear to be in the future.
        now = datetime.now(timezone.utc)
        rows = self.store.snapshot_workers(now=now)
        self.assertEqual([row["worker_id"] for row in rows], ["worker-a", "worker-b"])
        self.assertEqual(rows[0]["status"], "active")
        self.assertEqual(rows[1]["status"], "degraded")
        self.assertEqual(set(rows[0]), {"worker_id", "status", "last_seen_at"})
        self.assertNotIn("agent_id", rows[0])
        self.assertNotIn("last_error_code", rows[1])

    def test_worker_snapshot_maps_stopped_and_expired_workers(self):
        self.store.heartbeat(worker_id="worker-stopped", agent_ids=("a",), status="stopped")
        self.store.heartbeat(worker_id="worker-stale", agent_ids=("b",), status="running")
        # Sample after heartbeat publication; the explicit stale timestamp is
        # then safely older than the observation clock.
        now = datetime.now(timezone.utc)
        with closing(sqlite3.connect(self.path)) as db, db:
            old = (now - timedelta(hours=1)).isoformat()
            db.execute(
                "UPDATE specialist_agent_heartbeats SET last_seen_at=? WHERE worker_id=?",
                (old, "worker-stale"),
            )
        rows = {row["worker_id"]: row for row in self.store.snapshot_workers(now=now)}
        self.assertEqual(rows["worker-stopped"]["status"], "stopped")
        self.assertEqual(rows["worker-stale"]["status"], "stale")

    def test_worker_snapshot_future_timestamp_is_stale(self):
        now = datetime.now(timezone.utc)
        self.store.heartbeat(worker_id="worker-a", agent_ids=("a",), status="running")
        future = (now + timedelta(minutes=10)).isoformat()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "UPDATE specialist_agent_heartbeats SET last_seen_at=?", (future,)
            )
        self.assertEqual(
            self.store.snapshot_workers(now=now)[0]["status"], "stale"
        )

    def test_worker_snapshot_is_bounded_and_validates_clock(self):
        for index in range(2):
            self.store.heartbeat(
                worker_id=f"worker-{index}", agent_ids=(f"agent-{index}",), status="running"
            )
        with self.assertRaises(ValueError):
            self.store.snapshot_workers(limit=1)
        with self.assertRaises(ValueError):
            self.store.snapshot_workers(now=datetime(2026, 12, 27, 12))
        with self.assertRaises(ValueError):
            self.store.snapshot_workers(limit=101)


if __name__ == "__main__":
    unittest.main()
