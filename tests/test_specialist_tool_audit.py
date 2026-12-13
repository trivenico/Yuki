import sqlite3
import math
import tempfile
import unittest
import uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone

from automation.specialist_tool_audit import (
    SpecialistToolAuditCapacityError,
    SpecialistToolAuditStore,
)


class SpecialistToolAuditStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "tool-audit.sqlite3")
        self.store = SpecialistToolAuditStore(self.path)

    def append(self, correlation_id=None, *, store=None):
        return (store or self.store).append(
            correlation_id=correlation_id or str(uuid.uuid4()),
            event_type="tool_execution", outcome="started",
            payload={"agent_id":"research","tool":"workspace.read"},
        )

    def test_hash_chain_and_correlated_paginated_history(self):
        correlation = str(uuid.uuid4())
        first = self.append(correlation)
        second = self.append(correlation)
        self.assertEqual((first["sequence"],second["sequence"]),(1,2))
        page = self.store.list_events(after_sequence=0,limit=1)
        self.assertEqual(len(page),1)
        self.assertEqual(page[0]["correlation_id"],correlation)
        self.assertEqual(self.store.list_events(after_sequence=1,limit=1)[0]["sequence"],2)
        self.assertTrue(self.store.verify_integrity()["valid"])

    def test_fixed_capacity_refuses_new_events_without_pruning_history(self):
        tiny = SpecialistToolAuditStore(str(Path(self.tmp.name)/"tiny.sqlite3"),max_entries=1)
        self.append(store=tiny)
        with self.assertRaises(SpecialistToolAuditCapacityError):
            self.append(store=tiny)
        self.assertEqual(len(tiny.list_events(limit=10)),1)
        self.assertTrue(tiny.verify_integrity()["valid"])

    def test_exact_agent_and_correlation_filters_and_capacity_status(self):
        correlation = str(uuid.uuid4())
        self.append(correlation)
        self.append()
        filtered = self.store.list_events(limit=10, agent_id="research", correlation_id=correlation)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["correlation_id"], correlation)
        status = self.store.get_status()
        self.assertEqual(status["entries"], 2)
        self.assertEqual(status["remaining"], 99_998)
        self.assertFalse(status["capacity_reached"])
        tiny = SpecialistToolAuditStore(str(Path(self.tmp.name) / "capacity.sqlite"), max_entries=1)
        self.append(store=tiny)
        self.assertTrue(tiny.get_status()["capacity_reached"])

    def test_reliability_metrics_count_outcomes_and_bounded_latency_samples(self):
        now = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
        occurred = (now - timedelta(minutes=30)).isoformat()
        for index in range(4):
            self.store.append(
                correlation_id=str(uuid.uuid4()), event_type="invocation_started",
                outcome="started", payload={"agent_id":"research"}, occurred_at=occurred,
            )
            self.store.append(
                correlation_id=str(uuid.uuid4()), event_type="invocation_completed",
                outcome="completed", payload={"agent_id":"research","duration_ms":100 + index * 100},
                occurred_at=occurred,
            )
        self.store.append(
            correlation_id=str(uuid.uuid4()), event_type="invocation_failed",
            outcome="failed", payload={"agent_id":"research","duration_ms":500},
            occurred_at=occurred,
        )
        metrics = self.store.get_reliability_metrics(
            window_seconds=3600, sample_limit=10, now=now,
        )
        research = metrics["agents"][0]
        self.assertEqual((research["started"], research["completed"], research["failed"]), (4, 4, 1))
        self.assertEqual(research["failure_rate"], 0.2)
        self.assertEqual(research["latency_samples"], 5)
        self.assertEqual(research["latency_min_ms"], 100)
        self.assertEqual(research["latency_max_ms"], 500)
        self.assertEqual(research["latency_avg_ms"], 300)
        self.assertFalse(metrics["sample_truncated"])

    def test_reliability_aggregation_rejects_excessive_agent_cardinality(self):
        now = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
        occurred = (now - timedelta(minutes=5)).isoformat()
        for index in range(201):
            self.store.append(
                correlation_id=str(uuid.uuid4()), event_type="invocation_completed",
                outcome="completed", payload={"agent_id":f"agent_{index}","duration_ms":10},
                occurred_at=occurred,
            )
        with self.assertRaisesRegex(ValueError, "agent_count_exceeds_limit"):
            self.store.get_reliability_metrics(window_seconds=3600, now=now)
        with self.assertRaisesRegex(ValueError, "agent_count_exceeds_limit"):
            self.store.get_reliability_trends(days=7, now=now)

    def test_reliability_trends_require_minimum_terminal_sample(self):
        now = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
        occurred = (now - timedelta(hours=1)).isoformat()
        for index in range(5):
            event_type = "invocation_failed" if index == 0 else "invocation_completed"
            outcome = "failed" if index == 0 else "completed"
            self.store.append(
                correlation_id=str(uuid.uuid4()), event_type=event_type,
                outcome=outcome, payload={"agent_id":"research"}, occurred_at=occurred,
            )
        trends = self.store.get_reliability_trends(
            days=7, minimum_terminal_events=5, now=now,
        )
        day = trends["agents"][0]["days"][0]
        self.assertEqual(day["terminal_events"], 5)
        self.assertEqual(day["failure_rate"], 0.2)
        self.assertEqual(day["signal"], "degradation")
        self.assertFalse(trends["sampled"])

    def test_tampered_payload_is_detected(self):
        self.append()
        from contextlib import closing
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE specialist_tool_audit SET payload_json=? WHERE sequence=1",
                       ('{"agent_id":"changed","tool":"workspace.read"}',))
        result = self.store.verify_integrity()
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"],"entry_hash_invalid")

    def test_rejects_non_json_payloads_and_naive_timestamps(self):
        with self.assertRaises(ValueError):
            self.store.append(correlation_id=str(uuid.uuid4()), event_type="tool_execution",
                              outcome="started", payload={"not_finite": math.nan})
        with self.assertRaises(ValueError):
            self.store.append(correlation_id=str(uuid.uuid4()), event_type="tool_execution",
                              outcome="started", payload={1: "non-string-key"})
        with self.assertRaises(ValueError):
            self.store.append(correlation_id=str(uuid.uuid4()), event_type="tool_execution",
                              outcome="started", payload={}, occurred_at="2026-12-13T10:00:00")

    def test_rejects_invalid_correlation_id_and_unbounded_page(self):
        with self.assertRaises(ValueError):
            self.store.append(correlation_id="not-a-uuid",event_type="tool_execution",
                              outcome="started",payload={})
        with self.assertRaises(ValueError):
            self.store.list_events(limit=201)


if __name__ == "__main__":
    unittest.main()
