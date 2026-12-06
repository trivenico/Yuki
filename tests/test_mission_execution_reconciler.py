import tempfile
import unittest
from pathlib import Path

from automation.mission_execution_reconciler import MissionExecutionReconciler
from automation.mission_store import MissionStore
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class MissionExecutionReconcilerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workflow = WorkflowRunStore(str(Path(self.tmp.name) / "workflow.sqlite3"))
        self.runtime = TaskRuntime(
            self.workflow,
            authorize=lambda actor, action, resource: actor in {"alice", "gate-worker"} and action in {
                "task:read", "task:evidence:attach",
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
            mission_id="mission-1", plan_id="plan-1", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "build", "executor_agent_id": "coder",
                "dependencies": [], "acceptance_criteria": ["build succeeds"],
            }]},
        )
        self.task = self.workflow.create(
            idempotency_key="exec-1", workflow_name="agent-coder-build",
            definition=[{"name": "execute", "action": "emit", "argument": "run",
                         "requires_approval": True}],
            owner_id="alice", agent_execution_spec_id="coder-spec",
            agent_execution_spec_sha256="a" * 64,
        )
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice",
            subtask_id="build", task_id=self.task.run_id,
        )
        approved = self.workflow.approve(
            self.task.run_id, actor_id="alice", session_id="approval-1",
            expected_version=self.task.version,
        )
        claimed = self.workflow.claim_next_executable(
            worker_id="gate-worker",
            spec_validator=lambda spec_id, digest: (True, False),
        )
        self.assertEqual(claimed.run_id, approved.run_id)
        self.completed = self.workflow.transition_with_event(
            claimed.run_id, expected_version=claimed.version, to_state="succeeded",
            event_kind="task.completed", actor_id="gate-worker",
            event_payload={"result": "ok"}, result={"status": "ok"},
            expected_lease_owner="gate-worker",
        )

    def _register_evidence(self, actor_id, task_id):
        task = self.runtime.get(actor_id=actor_id, task_id=task_id)
        return self.runtime.record_completed_evidence(
            actor_id=actor_id, task_id=task_id, expected_version=task.version,
            reference="e" * 32, sha256="b" * 64,
            media_type="text/plain", size_bytes=12,
        )

    def test_reconciles_only_after_registered_evidence_and_is_idempotent(self):
        self._register_evidence("gate-worker", self.task.run_id)
        reconciler = MissionExecutionReconciler(
            self.missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: owner == "alice",
            resolve_task_actor=lambda owner, mission, subtask, task, specialist: "gate-worker",
        )
        first = reconciler.reconcile(owner_id="alice", mission_id="mission-1")
        self.assertEqual(first["counts"]["reconciled"], 1)
        self.assertEqual(first["dispatches"], 0)
        second = reconciler.reconcile(owner_id="alice", mission_id="mission-1")
        self.assertEqual(second["counts"]["already_reconciled"], 1)
        self.assertEqual(second["counts"]["reconciled"], 0)
        self.assertEqual(
            self.missions.list_subtasks(
                mission_id="mission-1", owner_id="alice",
            )[0]["state"],
            "succeeded",
        )

    def test_missing_evidence_stays_pending_without_rerunning_work(self):
        reconciler = MissionExecutionReconciler(
            self.missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: True,
            resolve_task_actor=lambda owner, mission, subtask, task, specialist: "gate-worker",
        )
        report = reconciler.reconcile(owner_id="alice", mission_id="mission-1")
        self.assertEqual(report["counts"]["pending_evidence"], 1)
        self.assertEqual(report["dispatches"], 0)
        self.assertEqual(self.runtime.get(
            actor_id="gate-worker", task_id=self.task.run_id,
        ).state, "succeeded")
        self.assertEqual(self.missions.list_subtasks(
            mission_id="mission-1", owner_id="alice",
        )[0]["state"], "running")

    def test_recovers_staged_evidence_then_reconciles(self):
        calls = []
        def recover(owner_id, task_actor, task_id):
            calls.append((owner_id, task_actor, task_id))
            return self._register_evidence(task_actor, task_id)

        reconciler = MissionExecutionReconciler(
            self.missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: True,
            resolve_task_actor=lambda owner, mission, subtask, task, specialist: "gate-worker",
            recover_evidence=recover,
        )
        report = reconciler.reconcile(owner_id="alice", mission_id="mission-1")
        self.assertEqual(calls, [("alice", "gate-worker", self.task.run_id)])
        self.assertEqual(report["counts"]["evidence_recovered"], 1)
        self.assertEqual(report["counts"]["reconciled"], 1)

    def test_task_actor_is_not_assumed_to_be_mission_owner(self):
        self._register_evidence("gate-worker", self.task.run_id)
        reconciler = MissionExecutionReconciler(
            self.missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: owner == "alice",
            resolve_task_actor=lambda owner, mission, subtask, task, specialist: "gate-worker",
        )
        report = reconciler.reconcile(owner_id="alice", mission_id="mission-1")
        self.assertEqual(report["counts"]["reconciled"], 1)

    def test_missing_task_actor_resolution_fails_closed(self):
        reconciler = MissionExecutionReconciler(
            self.missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: True,
            resolve_task_actor=lambda owner, mission, subtask, task, specialist: "",
        )
        report = reconciler.reconcile(owner_id="alice", mission_id="mission-1")
        self.assertEqual(report["counts"]["rejected"], 1)
        self.assertEqual(report["counts"]["reconciled"], 0)

    def test_evidence_recovery_is_not_counted_without_journal_registration(self):
        reconciler = MissionExecutionReconciler(
            self.missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: True,
            resolve_task_actor=lambda owner, mission, subtask, task, specialist: "gate-worker",
            recover_evidence=lambda owner, actor, task: None,
        )
        report = reconciler.reconcile(owner_id="alice", mission_id="mission-1")
        self.assertEqual(report["counts"]["evidence_recovered"], 0)
        self.assertEqual(report["counts"]["pending_evidence"], 1)
        self.assertEqual(report["counts"]["reconciled"], 0)

    def test_task_actor_resolution_is_bound_to_exact_mission_assignment(self):
        resolved = []
        reconciler = MissionExecutionReconciler(
            self.missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: True,
            resolve_task_actor=lambda owner, mission, subtask, task, specialist: (
                resolved.append((owner, mission, subtask, task, specialist)) or "gate-worker"
            ),
        )
        report = reconciler.reconcile(owner_id="alice", mission_id="mission-1")
        self.assertEqual(report["counts"]["pending_evidence"], 1)
        self.assertEqual(resolved, [(
            "alice", "mission-1", "build", self.task.run_id, "coder",
        )])

    def test_reconciliation_authorization_fails_closed(self):
        reconciler = MissionExecutionReconciler(
            self.missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: False,
            resolve_task_actor=lambda owner, mission, subtask, task, specialist: "gate-worker",
        )
        with self.assertRaises(PermissionError):
            reconciler.reconcile(owner_id="alice", mission_id="mission-1")


if __name__ == "__main__":
    unittest.main()
