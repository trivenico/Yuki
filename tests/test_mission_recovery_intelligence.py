import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_recovery_intelligence import (
    MissionRecoveryDiagnosisConflict, MissionRecoveryIntelligence,
)
from automation.mission_store import MissionStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class MissionRecoveryIntelligenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "recovery.sqlite3")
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
            mission_id="recovery-mission", plan_id="recovery-plan",
            owner_id="alice", plan={"subtasks": [
                {"subtask_id": "research", "executor_agent_id": "researcher",
                 "dependencies": [], "acceptance_criteria": ["produce analysis"]},
                {"subtask_id": "review", "executor_agent_id": "reviewer",
                 "dependencies": ["research"], "acceptance_criteria": ["review analysis"]},
            ]},
        )
        self.evidence = MissionEvidenceStore(self.missions, self.runtime)
        self.snapshot = self.evidence.capture(
            actor_id="alice", mission_id="recovery-mission",
            idempotency_key="recovery-snapshot-01",
        )
        self.orchestration = MissionOrchestrationService(self.missions, self.runtime)
        self.service = MissionRecoveryIntelligence(
            self.missions, self.orchestration, self.evidence,
            authorize=lambda actor, action, mission: (
                actor == "alice" and mission == "recovery-mission"
                and action in {"mission:recovery:diagnose", "mission:recovery:read"}
            ),
        )

    def test_diagnosis_is_bounded_and_identifies_dependency_blockage(self):
        result = self.service.diagnose(
            actor_id="alice", mission_id="recovery-mission",
            snapshot_id=self.snapshot["snapshot_id"],
            idempotency_key="recovery-diagnosis-01",
        )
        diagnosis = result["diagnosis"]
        self.assertEqual(diagnosis["finding_count"], 2)
        by_id = {item["subtask_id"]: item for item in diagnosis["findings"]}
        self.assertEqual(by_id["research"]["category"], "not_started")
        self.assertEqual(by_id["review"]["category"], "dependency_blocked")
        self.assertEqual(by_id["review"]["unmet_dependencies"], ["research"])
        self.assertFalse(diagnosis["root_cause_verified"])
        self.assertEqual(diagnosis["automatic_actions_taken"], 0)
        self.assertTrue(diagnosis["human_approval_required"])

    def test_idempotent_replay_and_owner_scoped_read(self):
        first = self.service.diagnose(
            actor_id="alice", mission_id="recovery-mission",
            idempotency_key="recovery-diagnosis-02",
        )
        replay = self.service.diagnose(
            actor_id="alice", mission_id="recovery-mission",
            idempotency_key="recovery-diagnosis-02",
        )
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        loaded = self.service.get(actor_id="alice", diagnosis_id=first["diagnosis_id"])
        self.assertEqual(loaded["diagnosis_sha256"], first["diagnosis_sha256"])
        with self.assertRaises(KeyError):
            self.service.get(actor_id="mallory", diagnosis_id=first["diagnosis_id"])

    def test_stale_evidence_snapshot_is_rejected(self):
        with self.missions._connect() as db:
            db.execute(
                "UPDATE missions SET version=version+1 WHERE mission_id='recovery-mission'"
            )
        with self.assertRaises(MissionRecoveryDiagnosisConflict):
            self.service.diagnose(
                actor_id="alice", mission_id="recovery-mission",
                snapshot_id=self.snapshot["snapshot_id"],
                idempotency_key="recovery-diagnosis-stale",
            )

    def test_authorization_fails_closed(self):
        denied = MissionRecoveryIntelligence(
            self.missions, self.orchestration, self.evidence,
            authorize=lambda *args: False,
        )
        with self.assertRaises(PermissionError):
            denied.diagnose(
                actor_id="alice", mission_id="recovery-mission",
                idempotency_key="recovery-diagnosis-denied",
            )

    def test_diagnosis_records_are_append_only(self):
        result = self.service.diagnose(
            actor_id="alice", mission_id="recovery-mission",
            idempotency_key="recovery-diagnosis-append",
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.service._connect() as db:
                db.execute(
                    "DELETE FROM mission_recovery_diagnoses WHERE diagnosis_id=?",
                    (result["diagnosis_id"],),
                )


if __name__ == "__main__":
    unittest.main()
