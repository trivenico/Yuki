import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_recovery_intelligence import MissionRecoveryIntelligence
from automation.mission_recovery_planning import (
    MissionRecoveryPlanConflict, MissionRecoveryPlanningEngine,
)
from automation.mission_store import MissionStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class MissionRecoveryPlanningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "planning.sqlite3")
        self.workflow = WorkflowRunStore(db)
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "task:read", "task:create",
            },
        )
        self.missions = MissionStore(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:read",
            },
        )
        self.missions.create(
            mission_id="planning-mission", plan_id="planning-plan",
            owner_id="alice", plan={"subtasks": [
                {"subtask_id": "research", "executor_agent_id": "researcher",
                 "dependencies": [], "acceptance_criteria": ["produce analysis"]},
                {"subtask_id": "review", "executor_agent_id": "reviewer",
                 "dependencies": ["research"], "acceptance_criteria": ["review analysis"]},
            ]},
        )
        self.evidence = MissionEvidenceStore(self.missions, self.runtime)
        self.snapshot = self.evidence.capture(
            actor_id="alice", mission_id="planning-mission",
            idempotency_key="planning-snapshot-01",
        )
        self.diagnoses = MissionRecoveryIntelligence(
            self.missions, MissionOrchestrationService(self.missions, self.runtime),
            self.evidence,
            authorize=lambda actor, action, mission: actor == "alice" and action in {
                "mission:recovery:diagnose", "mission:recovery:read",
            },
        )
        diagnosis = self.diagnoses.diagnose(
            actor_id="alice", mission_id="planning-mission",
            snapshot_id=self.snapshot["snapshot_id"],
            idempotency_key="planning-diagnosis-01",
        )
        self.diagnosis_id = diagnosis["diagnosis_id"]
        self.engine = MissionRecoveryPlanningEngine(
            self.missions, self.diagnoses,
            authorize=lambda actor, action, mission: actor == "alice" and action in {
                "mission:recovery:plan", "mission:recovery:read",
            },
        )

    def test_plan_contains_bounded_options_risks_and_verification(self):
        result = self.engine.create(
            actor_id="alice", diagnosis_id=self.diagnosis_id,
            idempotency_key="planning-plan-0001",
        )
        plan = result["plan"]
        self.assertEqual(plan["step_count"], 2)
        by_id = {step["subtask_id"]: step for step in plan["steps"]}
        self.assertEqual(by_id["research"]["specialist_id"], "researcher")
        self.assertEqual(by_id["research"]["recommended_option"], "prepare_assigned_specialist_task")
        self.assertEqual(by_id["review"]["recommended_option"], "resolve_unmet_predecessors_first")
        self.assertEqual(by_id["review"]["unmet_dependencies"], ["research"])
        self.assertTrue(by_id["review"]["verification_steps"])
        self.assertTrue(all(step["approval_required"] for step in plan["steps"]))
        self.assertFalse(plan["root_cause_verified"])
        self.assertFalse(plan["execution_started"])
        self.assertFalse(plan["mission_accepted"])
        self.assertEqual(plan["automatic_actions_taken"], 0)

    def test_plan_replay_and_owner_scoped_integrity_read(self):
        first = self.engine.create(
            actor_id="alice", diagnosis_id=self.diagnosis_id,
            idempotency_key="planning-plan-0002",
        )
        replay = self.engine.create(
            actor_id="alice", diagnosis_id=self.diagnosis_id,
            idempotency_key="planning-plan-0002",
        )
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        loaded = self.engine.get(actor_id="alice", plan_id=first["plan_id"])
        self.assertEqual(loaded["plan_sha256"], first["plan_sha256"])
        with self.assertRaises(KeyError):
            self.engine.get(actor_id="mallory", plan_id=first["plan_id"])

    def test_stale_diagnosis_cannot_be_planned(self):
        with self.missions._connect() as db:
            db.execute("UPDATE missions SET version=version+1 WHERE mission_id='planning-mission'")
        with self.assertRaises(MissionRecoveryPlanConflict):
            self.engine.create(
                actor_id="alice", diagnosis_id=self.diagnosis_id,
                idempotency_key="planning-stale-0001",
            )

    def test_authorization_fails_closed(self):
        denied = MissionRecoveryPlanningEngine(
            self.missions, self.diagnoses, authorize=lambda *args: False,
        )
        with self.assertRaises(PermissionError):
            denied.create(
                actor_id="alice", diagnosis_id=self.diagnosis_id,
                idempotency_key="planning-denied-01",
            )

    def test_plans_are_append_only(self):
        result = self.engine.create(
            actor_id="alice", diagnosis_id=self.diagnosis_id,
            idempotency_key="planning-append-01",
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.engine._connect() as db:
                db.execute(
                    "DELETE FROM mission_recovery_plans WHERE plan_id=?",
                    (result["plan_id"],),
                )


if __name__ == "__main__":
    unittest.main()
