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
