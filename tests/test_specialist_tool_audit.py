import sqlite3
from datetime import datetime, timedelta, timezone
import tempfile
from contextlib import closing
import unittest
import uuid
from pathlib import Path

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

    def test_reliability_metrics_bound_latency_sample_and_validate_window(self):
        correlation = str(uuid.uuid4())
        for duration in (5, 15, 25):
            self.store.append(correlation_id=correlation, event_type="invocation_started",
                              outcome="started", payload={"agent_id": "research"})
            self.store.append(correlation_id=correlation, event_type="invocation_completed",
                              outcome="completed", payload={"agent_id": "research",
                                                             "duration_ms": duration})
        metrics = self.store.get_reliability_metrics(window_seconds=3600, sample_limit=2)
        research = next(item for item in metrics["agents"] if item["agent_id"] == "research")
        self.assertEqual(research["started"], 3)
        self.assertEqual(research["completed"], 3)
        self.assertEqual(research["latency_samples"], 2)
        self.assertEqual(research["latency_min_ms"], 15)
        self.assertEqual(research["latency_max_ms"], 25)
        self.assertTrue(metrics["sample_truncated"])
        self.assertEqual(metrics["terminal_event_sample_count"], 2)
        with self.assertRaises(ValueError):
            self.store.get_reliability_metrics(window_seconds=59)

    def test_daily_reliability_trends_flag_degradation_conservatively(self):
        for index in range(5):
            correlation = str(uuid.uuid4())
            self.store.append(correlation_id=correlation, event_type="invocation_started",
                              outcome="started", payload={"agent_id": "research"})
            event_type = "invocation_failed" if index == 0 else "invocation_completed"
            outcome = "failed" if index == 0 else "completed"
            self.store.append(correlation_id=correlation, event_type=event_type,
                              outcome=outcome, payload={"agent_id": "research"})
        trends = self.store.get_reliability_trends(days=7)
        research = next(item for item in trends["agents"] if item["agent_id"] == "research")
        today = datetime.now(timezone.utc).date().isoformat()
        daily = next(item for item in research["days"] if item["date"] == today)
        self.assertEqual(daily["terminal_events"], 5)
        self.assertEqual(daily["failure_rate"], 0.2)
        self.assertEqual(daily["signal"], "degradation")
        self.assertTrue(trends["sampled"] is False)
        with self.assertRaises(ValueError):
            self.store.get_reliability_trends(days=31)

    def test_incidents_deduplicate_update_and_recover(self):
        for day_offset in (1, 0):
            occurred_at = (datetime.now(timezone.utc) - timedelta(days=day_offset)).isoformat()
            for index in range(5):
                correlation = str(uuid.uuid4())
                self.store.append(correlation_id=correlation, event_type="invocation_started",
                                  outcome="started", payload={"agent_id": "research"},
                                  occurred_at=occurred_at)
                event_type = "invocation_failed" if index == 0 else "invocation_completed"
                outcome = "failed" if index == 0 else "completed"
                self.store.append(correlation_id=correlation, event_type=event_type,
                                  outcome=outcome, payload={"agent_id": "research"},
                                  occurred_at=occurred_at)
        first = self.store.evaluate_reliability_incidents()
        self.assertEqual(len(first["created"]), 1)
        opened_events = self.store.list_incident_transitions()
        self.assertEqual(len(opened_events), 1)
        self.assertEqual(opened_events[0]["transition"], "opened")
        second = self.store.evaluate_reliability_incidents()
        self.assertEqual(second["created"], [])
        # Re-evaluation of unchanged evidence must not fabricate lifecycle events.
        self.assertEqual(len(self.store.list_incident_transitions()), 1)
        self.assertEqual(len(second["updated"]), 1)
        incidents = self.store.list_reliability_incidents()
        self.assertEqual(len(incidents), 1)
        self.assertEqual(incidents[0]["status"], "open")
        self.assertEqual(incidents[0]["severity"], "degradation")
        for index in range(30):
            correlation = str(uuid.uuid4())
            self.store.append(correlation_id=correlation, event_type="invocation_started",
                              outcome="started", payload={"agent_id": "research"})
            self.store.append(correlation_id=correlation, event_type="invocation_completed",
                              outcome="completed", payload={"agent_id": "research"})
        recovered = self.store.evaluate_reliability_incidents()
        self.assertEqual(len(recovered["recovered"]), 1)
        transitions = self.store.list_incident_transitions(limit=10)
        self.assertEqual([item["transition"] for item in transitions], ["opened", "recovered"])
        self.assertEqual(transitions[0]["incident_id"], transitions[1]["incident_id"])
        self.assertEqual(self.store.list_incident_transitions(
            after_event_id=transitions[0]["event_id"]), (transitions[1],))
        with self.assertRaises(ValueError):
            self.store.list_incident_transitions(after_event_id="invalid")
        self.assertEqual(self.store.list_reliability_incidents(status="open"), ())
        self.assertEqual(len(self.store.list_reliability_incidents(status="recovered")), 1)

    def test_severe_spike_opens_immediately_but_sparse_data_does_not(self):
        for index in range(4):
            correlation = str(uuid.uuid4())
            self.store.append(correlation_id=correlation, event_type="invocation_started",
                              outcome="started", payload={"agent_id": "severe"})
            event_type = "invocation_failed" if index < 3 else "invocation_completed"
            outcome = "failed" if index < 3 else "completed"
            self.store.append(correlation_id=correlation, event_type=event_type,
                              outcome=outcome, payload={"agent_id": "severe"})
        result = self.store.evaluate_reliability_incidents(minimum_terminal_events=3)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(self.store.list_reliability_incidents()[0]["severity"],
                         "severe_degradation")
        for index in range(2):
            correlation = str(uuid.uuid4())
            self.store.append(correlation_id=correlation, event_type="invocation_started",
                              outcome="started", payload={"agent_id": "sparse"})
            self.store.append(correlation_id=correlation, event_type="invocation_failed",
                              outcome="failed", payload={"agent_id": "sparse"})
        again = self.store.evaluate_reliability_incidents(minimum_terminal_events=3)
        self.assertEqual(again["created"], [])
        self.assertNotIn("sparse", [item["agent_id"] for item in
                                    self.store.list_reliability_incidents()])

    def test_incident_scan_schedule_lease_completion_and_backoff(self):
        now = datetime(2026, 12, 7, 8, tzinfo=timezone.utc)
        initial = self.store.get_incident_scan_schedule()
        self.assertFalse(initial["enabled"])
        configured = self.store.configure_incident_scan_schedule(
            enabled=True, interval_seconds=3600, now=now,
        )
        self.assertEqual(configured["next_run_at"], now.isoformat())
        lease = self.store.claim_due_incident_scan(worker_id="scan-a", now=now)
        self.assertIsNotNone(lease)
        self.assertIsNone(self.store.claim_due_incident_scan(
            worker_id="scan-b", now=now + timedelta(seconds=1),
        ))
        failed = self.store.fail_incident_scan(
            lease_token=lease["lease_token"], now=now + timedelta(seconds=2),
        )
        self.assertEqual(failed["consecutive_failures"], 1)
        self.assertEqual(failed["next_run_at"],
                         (now + timedelta(seconds=62)).isoformat())
        next_lease = self.store.claim_due_incident_scan(
            worker_id="scan-b", now=now + timedelta(seconds=62),
        )
        self.assertIsNotNone(next_lease)
        completed = self.store.complete_incident_scan(
            lease_token=next_lease["lease_token"], now=now + timedelta(seconds=63),
        )
        self.assertEqual(completed["consecutive_failures"], 0)
        self.assertEqual(completed["last_run_at"],
                         (now + timedelta(seconds=63)).isoformat())
        disabled = self.store.configure_incident_scan_schedule(
            enabled=False, interval_seconds=3600, now=now + timedelta(seconds=64),
        )
        self.assertIsNone(disabled["next_run_at"])
        self.assertIsNone(self.store.claim_due_incident_scan(
            worker_id="scan-c", now=now + timedelta(days=1),
        ))
        with self.assertRaises(ValueError):
            self.store.configure_incident_scan_schedule(
                enabled=True, interval_seconds=30, now=now,
            )

    def test_incident_evaluation_uses_injected_aware_clock(self):
        now = datetime(2026, 12, 7, 8, tzinfo=timezone.utc)
        trends = self.store.get_reliability_trends(now=now, days=3)
        self.assertEqual(trends["window_ended_date"], "2026-12-07")
        result = self.store.evaluate_reliability_incidents(now=now)
        self.assertEqual(result["evaluated_at"], now.isoformat())
        self.assertEqual(result["window_date"], "2026-12-07")
        with self.assertRaisesRegex(ValueError, "must_be_aware"):
            self.store.evaluate_reliability_incidents(
                now=datetime(2026, 12, 7, 8),
            )

    def test_tampered_payload_is_detected(self):
        self.append()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE specialist_tool_audit SET payload_json=? WHERE sequence=1",
                       ('{"agent_id":"changed","tool":"workspace.read"}',))
        result = self.store.verify_integrity()
        self.assertFalse(result["valid"])
        self.assertEqual(result["reason"],"entry_hash_invalid")

    def test_rejects_invalid_correlation_id_and_unbounded_page(self):
        with self.assertRaises(ValueError):
            self.store.append(correlation_id="not-a-uuid",event_type="tool_execution",
                              outcome="started",payload={})
        with self.assertRaises(ValueError):
            self.store.list_events(limit=201)


if __name__ == "__main__":
    unittest.main()
