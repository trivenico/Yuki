import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_remediation_store import (
    MissionRemediationConflict, MissionRemediationStore,
)
from automation.mission_store import MissionStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class MissionRemediationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "mission.sqlite3")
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
                "mission:create", "mission:read", "mission:task:link",
                "mission:task:complete",
            },
        )
        self.missions.create(
            mission_id="remediation-mission", plan_id="remediation-plan",
            owner_id="alice", plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["provide a sourced analysis"],
            }]},
        )
        self.task = self.workflow.create(
            idempotency_key="remediation-task-0001",
            workflow_name="agent-researcher-analysis",
            definition=[{"name": "analysis", "action": "emit", "argument": "research", "requires_approval": True}],
            owner_id="alice",
        )
        self.missions.link_task(
            mission_id="remediation-mission", owner_id="alice",
            subtask_id="research", task_id=self.task.run_id,
        )
        self.evidence = MissionEvidenceStore(self.missions, self.runtime)
        self.snapshot = self.evidence.capture(
            actor_id="alice", mission_id="remediation-mission",
            idempotency_key="remediation-evidence-01",
        )
        self.store = MissionRemediationStore(
            self.evidence,
            authorize=lambda actor, action, mission: (
                (actor == "alice" and action in {"mission:remediation:propose", "mission:remediation:read"})
                or (actor == "bob" and action in {"mission:remediation:decide", "mission:remediation:read"})
            ),
            human_approver=lambda actor, owner, mission, snapshot: (
                actor == "bob" and owner == "alice"
                and mission == "remediation-mission"
                and snapshot == self.snapshot["snapshot_id"]
            ),
        )

    def propose(self, key="remediation-proposal-0001"):
        return self.store.propose(
            owner_id="alice", actor_id="alice",
            snapshot_id=self.snapshot["snapshot_id"], subtask_id="research",
            category="missing_evidence", idempotency_key=key,
        )

    def test_proposal_is_bound_to_snapshot_and_idempotent(self):
        first = self.propose()
        replay = self.propose()
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        report = self.store.get(
            owner_id="alice", actor_id="alice", proposal_id=first["proposal_id"],
        )
        self.assertEqual(report["snapshot_sha256"], self.snapshot["snapshot_sha256"])
        self.assertEqual(report["mission_version"], self.snapshot["snapshot"]["mission_version"])
        self.assertEqual(report["assigned_specialist"], "researcher")
        self.assertIsNone(report["decision"])
        self.assertFalse(report["execution_started"])
        self.assertFalse(report["mission_accepted"])

    def test_human_decision_requires_separate_authorized_actor(self):
        proposal = self.propose()
        with self.assertRaises(PermissionError):
            self.store.decide(
                owner_id="alice", actor_id="alice", proposal_id=proposal["proposal_id"],
                decision="approved", rationale="Looks good.", idempotency_key="remediation-decision-01",
            )
        approved = self.store.decide(
            owner_id="alice", actor_id="bob", proposal_id=proposal["proposal_id"],
            decision="approved", rationale="Approved for a separately gated execution step.",
            idempotency_key="remediation-decision-01",
        )
        self.assertFalse(approved["replayed"])
        replay = self.store.decide(
            owner_id="alice", actor_id="bob", proposal_id=proposal["proposal_id"],
            decision="approved", rationale="Approved for a separately gated execution step.",
            idempotency_key="remediation-decision-01",
        )
        self.assertTrue(replay["replayed"])
        report = self.store.get(
            owner_id="alice", actor_id="alice", proposal_id=proposal["proposal_id"],
        )
        self.assertEqual(report["decision"]["decision"], "approved")
        self.assertFalse(report["task_created"])

    def test_rejection_is_terminal_and_does_not_execute(self):
        proposal = self.propose()
        self.store.decide(
            owner_id="alice", actor_id="bob", proposal_id=proposal["proposal_id"],
            decision="rejected", rationale="Evidence does not justify another run.",
            idempotency_key="remediation-decision-reject",
        )
        with self.assertRaises(MissionRemediationConflict):
            self.store.decide(
                owner_id="alice", actor_id="bob", proposal_id=proposal["proposal_id"],
                decision="approved", rationale="Changed mind.", idempotency_key="remediation-decision-approve",
            )
        report = self.store.get(
            owner_id="alice", actor_id="alice", proposal_id=proposal["proposal_id"],
        )
        self.assertEqual(report["decision"]["decision"], "rejected")
        self.assertFalse(report["execution_started"])

    def test_authorization_and_justification_fail_closed(self):
        with self.assertRaises(PermissionError):
            self.store.propose(
                owner_id="alice", actor_id="mallory",
                snapshot_id=self.snapshot["snapshot_id"], subtask_id="research",
                category="missing_evidence", idempotency_key="remediation-denied-01",
            )
        with self.assertRaises(MissionRemediationConflict):
            self.store.propose(
                owner_id="alice", actor_id="alice",
                snapshot_id=self.snapshot["snapshot_id"], subtask_id="research",
                category="execution_failed", idempotency_key="remediation-wrong-category",
            )

    def test_stale_snapshot_cannot_be_approved(self):
        proposal = self.propose()
        approved = self.workflow.approve(
            self.task.run_id, actor_id="alice", session_id="remediation-session",
            expected_version=self.task.version,
        )
        claimed = self.workflow.claim_next(worker_id="alice", lease_seconds=60)
        self.workflow.transition_with_event(
            claimed.run_id, expected_version=claimed.version, to_state="succeeded",
            event_kind="task.completed", actor_id="alice",
            event_payload={"state_version": claimed.version + 1},
            expected_lease_owner="alice",
            result={
                "schema_version": 1, "output_kind": "text", "specialist": "researcher",
                "output": "A completed analysis.",
                "provenance": {
                    "evidence_basis": "supplied_material",
                    "verified_externally": False,
                },
                "limitations": [],
            },
        )
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="remediation-mission",
            subtask_id="research", task_id=approved.run_id,
        )
        with self.assertRaises(MissionRemediationConflict):
            self.store.decide(
                owner_id="alice", actor_id="bob", proposal_id=proposal["proposal_id"],
                decision="approved", rationale="Attempt stale approval.",
                idempotency_key="remediation-stale-decision",
            )

    def test_proposals_and_decisions_are_append_only(self):
        proposal = self.propose()
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store._connect() as db:
                db.execute(
                    "UPDATE mission_remediation_proposals SET category='review_rework' WHERE proposal_id=?",
                    (proposal["proposal_id"],),
                )
        self.store.decide(
            owner_id="alice", actor_id="bob", proposal_id=proposal["proposal_id"],
            decision="approved", rationale="Approved.", idempotency_key="remediation-append-only",
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store._connect() as db:
                db.execute(
                    "DELETE FROM mission_remediation_decisions WHERE proposal_id=?",
                    (proposal["proposal_id"],),
                )


if __name__ == "__main__":
    unittest.main()
