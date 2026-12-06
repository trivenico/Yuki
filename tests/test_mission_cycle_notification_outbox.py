import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.mission_cycle_ledger import MissionCycleLedger
from automation.mission_cycle_notification_outbox import MissionCycleNotificationOutbox
from automation.workflow_store import WorkflowRunStore


class MissionCycleNotificationOutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        store = WorkflowRunStore(str(Path(self.tmp.name) / "cycles.db"))
        self.ledger = MissionCycleLedger(store, authorize=lambda owner, action, mission: owner == "alice" and mission in {"mission-1", "mission-auto"})
        cycle = self.ledger.start(owner_id="alice", mission_id="mission-1", idempotency_key="alert-cycle-1", max_tasks=1)
        self.ledger.finish(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"], status="failed", report={}, error_code="worker_failed")
        self.ledger.evaluate_alerts(owner_id="alice", mission_id="mission-1", failure_threshold=1)
        self.path = store.database_path
        self.now = [100]
        self.calls = []
        self.destinations = [{"destination_id": "ops-email", "channel": "email"}, {"destination_id": "ops-hook", "channel": "webhook"}]
        self.outbox = MissionCycleNotificationOutbox(
            database_path=self.path,
            authorize=lambda owner, action, mission: owner == "alice" and action in {"mission:cycle:read", "mission:cycle:write"},
            destinations_for_mission=lambda owner, mission: self.destinations,
            deliver=self.deliver, clock=lambda: self.now[0], max_attempts=2,
        )

    def deliver(self, destination_id, channel, payload, idempotency_key):
        self.calls.append((destination_id, channel, payload, idempotency_key))
        return destination_id == "ops-email"

    def test_enqueue_is_idempotent_and_payload_is_narrow(self):
        event = self.ledger.list_alert_events(owner_id="alice", mission_id="mission-1")["items"][0]
        first = self.outbox.enqueue_alert_events(owner_id="alice", mission_id="mission-1", event_ids=[event["event_id"]])
        again = self.outbox.enqueue_alert_events(owner_id="alice", mission_id="mission-1", event_ids=[event["event_id"]])
        self.assertEqual(first, {"queued": 2, "destinations": 2})
        self.assertEqual(again, {"queued": 0, "destinations": 2})
        rows = self.outbox.list_deliveries(owner_id="alice", mission_id="mission-1")
        self.assertEqual(len(rows), 2)
        self.assertNotIn("report", str(rows))
        self.assertNotIn("worker_failed", str(rows))

    def test_dispatch_retries_and_uses_stable_idempotency_key(self):
        event = self.ledger.list_alert_events(owner_id="alice", mission_id="mission-1")["items"][0]
        self.outbox.enqueue_alert_events(owner_id="alice", mission_id="mission-1", event_ids=[event["event_id"]])
        report = self.outbox.dispatch_due(owner_id="alice", mission_id="mission-1")
        self.assertEqual(report["delivered"], 1)
        self.assertEqual(report["retried"], 1)
        failed_key = next(call[3] for call in self.calls if call[0] == "ops-hook")
        self.now[0] += 5
        second = self.outbox.dispatch_due(owner_id="alice", mission_id="mission-1")
        self.assertEqual(second["dead"], 1)
        self.assertEqual(next(call[3] for call in self.calls if call[0] == "ops-hook"), failed_key)

    def test_alert_transition_atomically_creates_outbox_rows(self):
        cycle = self.ledger.start(
            owner_id="alice", mission_id="mission-auto",
            idempotency_key="alert-cycle-auto", max_tasks=1,
        )
        self.ledger.finish(
            owner_id="alice", mission_id="mission-auto", cycle_id=cycle["cycle_id"],
            status="failed", report={"private": "excluded"}, error_code="secret_failure_detail",
        )
        self.outbox.prepare_mission(owner_id="alice", mission_id="mission-auto")
        result = self.ledger.evaluate_alerts(
            owner_id="alice", mission_id="mission-auto", failure_threshold=1,
        )
        self.assertEqual(result["opened"], 1)
        rows = self.outbox.list_deliveries(owner_id="alice", mission_id="mission-auto")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["status"] == "pending" for row in rows))
        self.assertNotIn("secret_failure_detail", str(rows))
        # A refresh with unchanged trusted destinations must not cancel queued work.
        self.outbox.prepare_mission(owner_id="alice", mission_id="mission-auto")
        report = self.outbox.dispatch_due(owner_id="alice", mission_id="mission-auto")
        self.assertEqual(report["claimed"], 2)

    def test_revoked_destination_cancels_queued_delivery(self):
        cycle = self.ledger.start(owner_id="alice", mission_id="mission-auto", idempotency_key="alert-cycle-revoke", max_tasks=1)
        self.ledger.finish(owner_id="alice", mission_id="mission-auto", cycle_id=cycle["cycle_id"], status="failed", report={}, error_code="worker_failed")
        self.outbox.prepare_mission(owner_id="alice", mission_id="mission-auto")
        self.ledger.evaluate_alerts(owner_id="alice", mission_id="mission-auto", failure_threshold=1)
        self.destinations = []
        self.outbox.prepare_mission(owner_id="alice", mission_id="mission-auto")
        report = self.outbox.dispatch_due(owner_id="alice", mission_id="mission-auto")
        self.assertEqual(report["claimed"], 0)
        rows = self.outbox.list_deliveries(owner_id="alice", mission_id="mission-auto")
        self.assertEqual({row["status"] for row in rows}, {"cancelled"})
        self.assertEqual(self.calls, [])

    def test_rejects_unknown_events_and_unauthorized_access(self):
        with self.assertRaises(ValueError):
            self.outbox.enqueue_alert_events(owner_id="alice", mission_id="mission-1", event_ids=[9999])
        with self.assertRaises(PermissionError):
            self.outbox.list_deliveries(owner_id="mallory", mission_id="mission-1")


if __name__ == "__main__":
    unittest.main()
