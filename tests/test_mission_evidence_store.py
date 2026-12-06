import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.mission_evidence_store import MissionEvidenceConflict, MissionEvidenceStore
from automation.mission_store import MissionStore
from automation.specialist_result import SpecialistResult
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class MissionEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "yuki.sqlite3")
        self.workflow = WorkflowRunStore(db)
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "task:read", "task:create", "task:claim", "task:complete",
            },
        )
        self.missions = MissionStore(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:read", "mission:task:link", "mission:task:complete",
            },
        )
        self.missions.create(
            mission_id="mission-evidence", plan_id="plan-evidence", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["provide analysis"],
            }]},
        )
        self.task = self.workflow.create(
            idempotency_key="mission-evidence-task", workflow_name="specialist",
            definition=[{"name": "analysis", "action": "emit", "argument": "research", "requires_approval": True}],
            owner_id="alice",
        )
        self.missions.link_task(
            mission_id="mission-evidence", owner_id="alice",
            subtask_id="research", task_id=self.task.run_id,
        )
        self.evidence = MissionEvidenceStore(self.missions, self.runtime)

    def complete(self, *, specialist="researcher", externally_verified=False):
        approved = self.workflow.approve(
            self.task.run_id, actor_id="alice", session_id="session-evidence",
            expected_version=self.task.version,
        )
        claimed = self.workflow.claim_next(worker_id="alice", lease_seconds=60)
        self.assertEqual(claimed.run_id, approved.run_id)
        payload = SpecialistResult(
            specialist=specialist, output="Findings based on supplied material.",
        ).to_payload()
        if externally_verified:
            payload["provenance"]["verified_externally"] = True
        return self.workflow.transition_with_event(
            claimed.run_id, expected_version=claimed.version, to_state="succeeded",
            event_kind="task.completed", actor_id="alice",
            event_payload={"state_version": claimed.version + 1},
            expected_lease_owner="alice", result=payload,
        )

    def test_capture_preserves_assignment_and_unverified_provenance(self):
        self.complete()
        result = self.evidence.capture(
            actor_id="alice", mission_id="mission-evidence",
            idempotency_key="capture-evidence-01",
        )
        self.assertFalse(result["replayed"])
        snapshot = result["snapshot"]
        self.assertEqual(snapshot["status"], "complete")
        self.assertEqual(snapshot["findings"][0]["specialist"], "researcher")
        self.assertEqual(snapshot["findings"][0]["task_id"], self.task.run_id)
        self.assertFalse(snapshot["findings"][0]["verified_externally"])
        self.assertTrue(snapshot["requires_human_review"])
        replay = self.evidence.capture(
            actor_id="alice", mission_id="mission-evidence",
            idempotency_key="capture-evidence-01",
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["snapshot_id"], result["snapshot_id"])

    def test_capture_rejects_result_from_wrong_specialist(self):
        self.complete(specialist="coder")
        with self.assertRaises(ValueError):
            self.evidence.capture(
                actor_id="alice", mission_id="mission-evidence",
                idempotency_key="capture-wrong-agent",
            )

    def test_capture_rejects_self_asserted_external_verification(self):
        self.complete(externally_verified=True)
        with self.assertRaises(ValueError):
            self.evidence.capture(
                actor_id="alice", mission_id="mission-evidence",
                idempotency_key="capture-false-verification",
            )

    def test_incomplete_task_is_not_promoted_to_finding(self):
        result = self.evidence.capture(
            actor_id="alice", mission_id="mission-evidence",
            idempotency_key="capture-pending-01",
        )
        self.assertEqual(result["snapshot"]["status"], "incomplete")
        self.assertEqual(result["snapshot"]["findings"], [])
        self.assertEqual(result["snapshot"]["incomplete_subtasks"], ["research"])

    def test_unlinked_mission_subtasks_are_reported_incomplete(self):
        self.missions.create(
            mission_id="mission-unlinked", plan_id="plan-unlinked", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "security-review", "executor_agent_id": "security",
                "dependencies": [], "acceptance_criteria": ["review complete"],
            }]},
        )
        result = self.evidence.capture(
            actor_id="alice", mission_id="mission-unlinked",
            idempotency_key="capture-unlinked-01",
        )
        self.assertEqual(result["snapshot"]["status"], "incomplete")
        self.assertEqual(result["snapshot"]["incomplete_subtasks"], ["security-review"])

    def test_snapshot_read_is_owner_scoped_and_integrity_checked(self):
        self.complete()
        result = self.evidence.capture(
            actor_id="alice", mission_id="mission-evidence",
            idempotency_key="capture-read-01",
        )
        with self.assertRaises(KeyError):
            self.evidence.get(actor_id="bob", snapshot_id=result["snapshot_id"])
        loaded = self.evidence.get(actor_id="alice", snapshot_id=result["snapshot_id"])
        self.assertEqual(loaded["snapshot_sha256"], result["snapshot_sha256"])

    def test_snapshot_is_append_only_and_idempotency_conflicts_on_changed_mission(self):
        self.complete()
        first = self.evidence.capture(
            actor_id="alice", mission_id="mission-evidence",
            idempotency_key="capture-conflict-01",
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.evidence._connect() as db:
                db.execute("""UPDATE mission_evidence_snapshots
                    SET snapshot_sha256=? WHERE mission_id=? AND idempotency_key=?""",
                    ("0" * 64, "mission-evidence", "capture-conflict-01"))
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="mission-evidence",
            subtask_id="research", task_id=self.task.run_id,
        )
        with self.assertRaises(MissionEvidenceConflict):
            self.evidence.capture(
                actor_id="alice", mission_id="mission-evidence",
                idempotency_key="capture-conflict-01",
            )
        replay = self.evidence.capture(
            actor_id="alice", mission_id="mission-evidence",
            idempotency_key="capture-conflict-02",
        )
        self.assertNotEqual(first["snapshot_sha256"], replay["snapshot_sha256"])


if __name__ == "__main__":
    unittest.main()
