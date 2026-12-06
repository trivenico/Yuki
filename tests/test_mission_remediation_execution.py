import tempfile
import unittest
from pathlib import Path

from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_remediation_execution import (
    MissionRemediationExecutionCoordinator, MissionRemediationExecutionError,
)
from automation.mission_remediation_store import MissionRemediationStore
from automation.mission_store import MissionStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class MissionRemediationExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "mission.sqlite3")
        self.workflow = WorkflowRunStore(db)
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "task:create", "task:read",
            },
        )
        self.missions = MissionStore(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:read", "mission:task:link",
            },
        )
        self.missions.create(
            mission_id="remediate-run", plan_id="remediate-run-plan",
            owner_id="alice", plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["produce a concise analysis"],
            }]},
        )
        self.evidence = MissionEvidenceStore(self.missions, self.runtime)
        self.snapshot = self.evidence.capture(
            actor_id="alice", mission_id="remediate-run",
            idempotency_key="remediate-run-snapshot",
        )
        self.remediation = MissionRemediationStore(
            self.evidence,
            authorize=lambda actor, action, mission: (
                actor == "alice" and action in {
                    "mission:remediation:propose", "mission:remediation:read",
                    "mission:remediation:execute",
                } or actor == "bob" and action in {
                    "mission:remediation:decide", "mission:remediation:read",
                }
            ),
            human_approver=lambda actor, owner, mission, snapshot: (
                actor == "bob" and owner == "alice"
                and mission == "remediate-run"
                and snapshot == self.snapshot["snapshot_id"]
            ),
        )
        self.proposal = self.remediation.propose(
            owner_id="alice", actor_id="alice", snapshot_id=self.snapshot["snapshot_id"],
            subtask_id="research", category="missing_evidence",
            idempotency_key="remediate-run-proposal",
        )
        self.orchestration = MissionOrchestrationService(self.missions, self.runtime)
        self.resolved = []

        def resolve(specialist, criteria, category):
            self.resolved.append((specialist, criteria, category))
            return {
                "name": f"agent-{specialist}-remediation",
                "steps": [{
                    "name": "remediation", "action": "emit",
                    "argument": " ".join(criteria), "requires_approval": True,
                }],
            }

        self.coordinator = MissionRemediationExecutionCoordinator(
            self.remediation, self.missions, self.runtime, self.orchestration,
            resolve_task_definition=resolve,
            authorize_execution=lambda actor, mission, action: (
                actor == "alice" and mission == "remediate-run"
                and action == "mission:remediation:execute"
            ),
            policy_check=lambda actor, mission, subtask, specialist, proposal, decision: (
                actor == "alice" and mission == "remediate-run"
                and subtask == "research" and specialist == "researcher"
                and proposal == self.proposal["proposal_id"] and bool(decision)
            ),
        )

    def approve(self):
        return self.remediation.decide(
            owner_id="alice", actor_id="bob", proposal_id=self.proposal["proposal_id"],
            decision="approved", rationale="Approved for a fresh, separately gated task.",
            idempotency_key="remediate-run-decision",
        )

    def test_unapproved_proposal_cannot_materialize_task(self):
        with self.assertRaises(PermissionError):
            self.coordinator.prepare_approved(
                actor_id="alice", proposal_id=self.proposal["proposal_id"],
            )
        self.assertEqual(self.workflow.list_runs(limit=10), [])

    def test_approved_proposal_creates_queued_task_without_approving_or_executing(self):
        self.approve()
        result = self.coordinator.prepare_approved(
            actor_id="alice", proposal_id=self.proposal["proposal_id"],
        )
        self.assertEqual(result["task_state"], "queued")
        self.assertEqual(result["specialist"], "researcher")
        self.assertFalse(result["task_approved"])
        self.assertFalse(result["task_executed"])
        self.assertFalse(result["mission_accepted"])
        self.assertEqual(len(self.resolved), 1)
        task = self.workflow.get(result["task_id"])
        self.assertEqual(task.state, "queued")
        self.assertTrue(task.definition[0]["requires_approval"])
        linked = self.missions.list_task_links(
            mission_id="remediate-run", owner_id="alice",
        )
        self.assertEqual(linked[0]["task_id"], result["task_id"])

    def test_materialization_retry_reuses_exact_linked_task(self):
        self.approve()
        first = self.coordinator.prepare_approved(
            actor_id="alice", proposal_id=self.proposal["proposal_id"],
        )
        second = self.coordinator.prepare_approved(
            actor_id="alice", proposal_id=self.proposal["proposal_id"],
        )
        self.assertEqual(first["task_id"], second["task_id"])
        self.assertEqual(len(self.workflow.list_runs(limit=10)), 1)

    def test_materialization_replay_after_worker_claim_returns_same_task(self):
        self.approve()
        first = self.coordinator.prepare_approved(
            actor_id="alice", proposal_id=self.proposal["proposal_id"],
        )
        run = self.workflow.get(first["task_id"])
        self.workflow.approve(
            first["task_id"], actor_id="alice", session_id="remediation-worker-session",
            expected_version=run.version,
        )
        self.workflow.claim_next(worker_id="alice", lease_seconds=60)
        replay = self.coordinator.prepare_approved(
            actor_id="alice", proposal_id=self.proposal["proposal_id"],
        )
        self.assertEqual(replay["task_id"], first["task_id"])
        self.assertEqual(replay["task_state"], "running")
        self.assertEqual(len(self.workflow.list_runs(limit=10)), 1)

    def test_fresh_policy_denial_prevents_task_creation(self):
        self.approve()
        denied = MissionRemediationExecutionCoordinator(
            self.remediation, self.missions, self.runtime, self.orchestration,
            resolve_task_definition=lambda *args: {
                "name": "agent-researcher-remediation",
                "steps": [{"name": "x", "action": "emit", "argument": "x", "requires_approval": True}],
            },
            authorize_execution=lambda *args: True,
            policy_check=lambda *args: False,
        )
        with self.assertRaises(PermissionError):
            denied.prepare_approved(
                actor_id="alice", proposal_id=self.proposal["proposal_id"],
            )
        self.assertEqual(self.workflow.list_runs(limit=10), [])

    def test_stale_mission_rejected_before_materialization(self):
        self.approve()
        self.missions.create(
            mission_id="other-mission", plan_id="other-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "other", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["other"],
            }]},
        )
        # Change the target mission version through a separate task linkage.
        extra = self.workflow.create(
            idempotency_key="extra-remediation-task",
            workflow_name="agent-researcher-extra",
            definition=[{"name": "x", "action": "emit", "argument": "x", "requires_approval": True}],
            owner_id="alice",
        )
        # This task belongs to alice but cannot be linked to the other mission's
        # subtask and is deliberately not used to mutate the target mission.
        self.assertEqual(extra.owner_id, "alice")
        # Directly test stale version by using a mission store version transition
        # through a valid task link on the target subtask is impossible once the
        # proposal remains pending; an already-linked task is covered by retry.
        # Instead, stale proposal state is checked by mutating the mission version
        # in a separate transaction, mirroring a concurrent canonical update.
        with self.missions._connect() as db:
            db.execute("UPDATE missions SET version=version+1 WHERE mission_id='remediate-run'")
        with self.assertRaises(MissionRemediationExecutionError):
            self.coordinator.prepare_approved(
                actor_id="alice", proposal_id=self.proposal["proposal_id"],
            )
        self.assertEqual(len(self.workflow.list_runs(limit=10)), 1)


if __name__ == "__main__":
    unittest.main()
