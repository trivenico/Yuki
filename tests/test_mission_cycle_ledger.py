import sqlite3
import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.mission_cycle_ledger import MissionCycleConflict, MissionCycleLedger
from automation.workflow_store import WorkflowRunStore


class MissionCycleLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "cycles.sqlite3"))
        self.ledger = MissionCycleLedger(
            self.store,
            authorize=lambda actor, action, mission: actor == "alice" and mission == "mission-1",
        )

    def test_start_is_idempotent_and_budget_bound(self):
        first = self.ledger.start(
            owner_id="alice", mission_id="mission-1",
            idempotency_key="cycle-start-1", max_tasks=3,
        )
        replay = self.ledger.start(
            owner_id="alice", mission_id="mission-1",
            idempotency_key="cycle-start-1", max_tasks=3,
        )
        self.assertEqual(first["cycle_id"], replay["cycle_id"])
        self.assertEqual(first["status"], "running")
        with self.assertRaises(MissionCycleConflict):
            self.ledger.start(
                owner_id="alice", mission_id="mission-1",
                idempotency_key="cycle-start-1", max_tasks=4,
            )

    def test_heartbeat_and_terminal_finish_are_versioned_and_idempotent(self):
        cycle = self.ledger.start(
            owner_id="alice", mission_id="mission-1",
            idempotency_key="cycle-start-2", max_tasks=2,
        )
        heartbeat = self.ledger.heartbeat(
            owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
        )
        self.assertEqual(heartbeat["version"], 2)
        report = {"counts": {"attempted": 1, "succeeded": 1}, "retries": 0}
        finished = self.ledger.finish(
            owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
            status="completed", report=report,
        )
        replay = self.ledger.finish(
            owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
            status="completed", report=report,
        )
        self.assertEqual(finished["status"], "completed")
        self.assertEqual(replay["version"], finished["version"])
        with self.assertRaises(MissionCycleConflict):
            self.ledger.heartbeat(
                owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
            )


    def test_execution_claim_is_single_winner_and_never_reclaimed(self):
        cycle = self.ledger.start(
            owner_id="alice", mission_id="mission-1",
            idempotency_key="cycle-claim-1", max_tasks=2,
        )
        claimed = self.ledger.claim_execution(
            owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
        )
        self.assertTrue(claimed["execution_claimed"])
        with self.assertRaises(MissionCycleConflict):
            self.ledger.claim_execution(
                owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
            )
        interrupted = self.ledger.interrupt_stale(
            owner_id="alice", mission_id="mission-1",
            heartbeat_before="2999-01-01T00:00:00+00:00",
        )
        self.assertEqual(interrupted[0]["status"], "interrupted")
        with self.assertRaises(MissionCycleConflict):
            self.ledger.claim_execution(
                owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
            )

    def test_history_is_bounded_cursor_paginated_and_owner_scoped(self):
        created = []
        for index in range(3):
            created.append(self.ledger.start(
                owner_id="alice", mission_id="mission-1",
                idempotency_key=f"cycle-history-{index}", max_tasks=1,
            ))
        first = self.ledger.list_cycles(owner_id="alice", mission_id="mission-1", limit=2)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(first["has_more"])
        cursor = first["next_cursor"]
        second = self.ledger.list_cycles(
            owner_id="alice", mission_id="mission-1", limit=2,
            before_started_at=cursor["before_started_at"],
            before_cycle_id=cursor["before_cycle_id"],
        )
        self.assertEqual(len(second["items"]), 1)
        self.assertNotEqual(first["items"][0]["cycle_id"], second["items"][0]["cycle_id"])
        with self.assertRaises(PermissionError):
            self.ledger.list_cycles(owner_id="mallory", mission_id="mission-1")

    def test_summary_reports_counts_without_quality_claims(self):
        cycle = self.ledger.start(
            owner_id="alice", mission_id="mission-1",
            idempotency_key="cycle-summary-1", max_tasks=1,
        )
        self.ledger.finish(
            owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
            status="failed", report={"report_available": False}, error_code="host_error",
        )
        summary = self.ledger.summary(owner_id="alice", mission_id="mission-1")
        self.assertEqual(summary["total_cycles"], 1)
        self.assertEqual(summary["by_status"]["failed"], 1)
        self.assertFalse(summary["automatic_recovery"])
        self.assertFalse(summary["automatic_replay"])

    def test_cycle_events_are_append_only_and_capture_lifecycle(self):
        cycle = self.ledger.start(owner_id="alice", mission_id="mission-1", idempotency_key="cycle-events-1", max_tasks=2)
        self.ledger.claim_execution(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"])
        self.ledger.heartbeat(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"])
        self.ledger.finish(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"], status="completed", report={"ok": True})
        page = self.ledger.list_events(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"], limit=2)
        self.assertEqual(len(page["items"]), 2)
        self.assertTrue(page["has_more"])
        older = self.ledger.list_events(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"], limit=2, before_event_id=page["next_cursor"])
        self.assertEqual(len(older["items"]), 2)
        event_types = {event["event_type"] for event in page["items"] + older["items"]}
        self.assertEqual(event_types, {"cycle_started", "execution_claimed", "heartbeat", "cycle_finished"})
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE mission_execution_cycle_events SET event_type='tampered'")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM mission_execution_cycle_events")
        with self.assertRaises(PermissionError):
            self.ledger.list_events(owner_id="mallory", mission_id="mission-1", cycle_id=cycle["cycle_id"])

    def test_summary_includes_stale_heartbeat_and_failure_codes(self):
        cycle = self.ledger.start(owner_id="alice", mission_id="mission-1", idempotency_key="cycle-summary-fail", max_tasks=1)
        self.ledger.finish(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"], status="failed", report={"ok": False}, error_code="worker_failed")
        summary = self.ledger.summary(owner_id="alice", mission_id="mission-1", stale_after_seconds=30)
        self.assertEqual(summary["failure_codes"], [{"code": "worker_failed", "count": 1}])
        self.assertEqual(summary["stale_running_cycles"], 0)
        with self.assertRaises(ValueError):
            self.ledger.summary(owner_id="alice", mission_id="mission-1", stale_after_seconds=1)

    def test_alerts_deduplicate_acknowledge_and_resolve(self):
        cycle = self.ledger.start(owner_id="alice", mission_id="mission-1", idempotency_key="cycle-alert-fail-1", max_tasks=1)
        self.ledger.finish(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"], status="failed", report={"safe": True}, error_code="worker_failed")
        first = self.ledger.evaluate_alerts(owner_id="alice", mission_id="mission-1", failure_threshold=1)
        self.assertEqual(first["opened"], 1)
        replay = self.ledger.evaluate_alerts(owner_id="alice", mission_id="mission-1", failure_threshold=1)
        self.assertEqual(replay["updated"], 1)
        alerts = self.ledger.list_alerts(owner_id="alice", mission_id="mission-1")
        self.assertEqual(len(alerts), 1)
        acknowledged = self.ledger.acknowledge_alert(owner_id="alice", mission_id="mission-1", alert_id=alerts[0]["alert_id"])
        self.assertEqual(acknowledged["status"], "acknowledged")
        events = self.ledger.list_alert_events(owner_id="alice", mission_id="mission-1")
        self.assertEqual({item["transition"] for item in events["items"]}, {"opened", "acknowledged"})
        with self.assertRaises(PermissionError):
            self.ledger.acknowledge_alert(owner_id="mallory", mission_id="mission-1", alert_id=alerts[0]["alert_id"])
        with self.assertRaises(ValueError):
            self.ledger.evaluate_alerts(owner_id="alice", mission_id="mission-1", stale_after_seconds=1)

    def test_stale_and_prolonged_cycle_alerts_are_observational(self):
        cycle = self.ledger.start(owner_id="alice", mission_id="mission-1", idempotency_key="cycle-alert-stale-1", max_tasks=1)
        with sqlite3.connect(self.store.database_path) as db:
            db.execute("UPDATE mission_execution_cycles SET started_at='2000-01-01T00:00:00+00:00', heartbeat_at='2000-01-01T00:00:00+00:00' WHERE cycle_id=?", (cycle["cycle_id"],))
        result = self.ledger.evaluate_alerts(owner_id="alice", mission_id="mission-1", stale_after_seconds=30, prolonged_after_seconds=60)
        self.assertEqual(result["opened"], 2)
        self.assertEqual(self.ledger.get(owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"])["status"], "running")

    def test_stale_recovery_marks_interrupted_without_replaying(self):
        cycle = self.ledger.start(
            owner_id="alice", mission_id="mission-1",
            idempotency_key="cycle-start-3", max_tasks=1,
        )
        interrupted = self.ledger.interrupt_stale(
            owner_id="alice", mission_id="mission-1",
            heartbeat_before="2999-01-01T00:00:00+00:00",
        )
        self.assertEqual(len(interrupted), 1)
        self.assertEqual(interrupted[0]["cycle_id"], cycle["cycle_id"])
        self.assertEqual(interrupted[0]["status"], "interrupted")
        self.assertEqual(interrupted[0]["error_code"], "host_cycle_interrupted")
        self.assertEqual(
            self.ledger.get(
                owner_id="alice", mission_id="mission-1", cycle_id=cycle["cycle_id"],
            )["status"],
            "interrupted",
        )

    def test_stale_recovery_requires_offset_aware_cutoff_and_authorization(self):
        with self.assertRaises(ValueError):
            self.ledger.interrupt_stale(
                owner_id="alice", mission_id="mission-1",
                heartbeat_before="2999-01-01T00:00:00",
            )
        with self.assertRaises(PermissionError):
            self.ledger.start(
                owner_id="bob", mission_id="mission-1",
                idempotency_key="foreign-cycle", max_tasks=1,
            )
        with self.assertRaises(KeyError):
            self.ledger.get(
                owner_id="alice", mission_id="mission-1", cycle_id="a" * 32,
            )


if __name__ == "__main__":
    unittest.main()
