import sqlite3
import tempfile
import unittest
from contextlib import closing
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
        # sqlite3.Connection.__exit__ commits/rolls back but does not close the
        # connection. Explicit closing is required for Windows temp-dir cleanup.
        with closing(sqlite3.connect(self.path)) as db, db:
            old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            db.execute("UPDATE specialist_agent_heartbeats SET last_seen_at=?", (old,))
        row = self.store.snapshot(stale_after_seconds=5)[0]
        self.assertEqual(row["status"], "stale")
        self.assertEqual(row["active_workers"], 0)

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
            self.store.heartbeat(worker_id="worker-a", agent_ids=(f"agent-{i}" for i in range(129)), status="running")
        with self.assertRaises(ValueError):
            self.store.heartbeat(worker_id="worker-a", agent_ids=("research",), status=["running"])

    def test_one_worker_can_report_the_curated_104_specialists(self):
        agent_ids = tuple(f"specialist-{index}" for index in range(100)) + (
            "research", "coding", "testing", "reporting",
        )
        self.store.heartbeat(
            worker_id="worker-fleet-a", agent_ids=agent_ids, status="running",
        )
        records = self.store.snapshot()
        self.assertEqual(len(records), 104)
        self.assertTrue(all(item["status"] == "healthy" for item in records))

    def test_future_heartbeat_is_not_treated_as_fresh(self):
        self.store.heartbeat(worker_id="worker-a", agent_ids=("research",), status="running")
        future = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE specialist_agent_heartbeats SET last_seen_at=?", (future,))
        row = self.store.snapshot(stale_after_seconds=5)[0]
        self.assertEqual(row["status"], "stale")
        self.assertEqual(row["active_workers"], 0)

    def test_private_database_permissions_on_posix(self):
        import os
        if os.name == "posix":
            self.assertEqual(Path(self.path).stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
