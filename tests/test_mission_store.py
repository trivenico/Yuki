import tempfile
import threading
import unittest
from pathlib import Path

from automation.mission_store import MissionConflict, MissionStore
from automation.workflow_store import WorkflowRunStore


class MissionStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workflow = WorkflowRunStore(str(Path(self.tmp.name) / "workflow.sqlite3"))
        self.missions = MissionStore(self.workflow, authorize=lambda actor, action, resource: actor == 'alice' and action in {'mission:create', 'mission:read', 'mission:task:link', 'mission:task:complete', 'mission:review:reconcile'})
        self.plan = {
            "subtasks": [
                {"subtask_id": "build", "executor_agent_id": "coder", "dependencies": [],
                 "acceptance_criteria": ["build succeeds"]},
                {"subtask_id": "review", "executor_agent_id": "reviewer", "dependencies": ["build"],
                 "acceptance_criteria": ["evidence verified"]},
            ]
        }
        self.mission = self.missions.create(
            mission_id="mission-1", plan_id="plan-1", owner_id="alice",
            plan=self.plan, initial_decision_digest="a" * 64,
        )

    def create_task(self, key="task-1"):
        return self.workflow.create(
            idempotency_key=key, workflow_name="coding",
            definition=[{"name": "execute", "action": "emit", "argument": "run", "requires_approval": True}],
            owner_id="alice",
        )

    def complete_task(self, task, key="task-1", *, register_evidence=True):
        approved = self.workflow.approve(
            task.run_id, actor_id="alice", session_id="session-" + key,
            expected_version=task.version,
        )
        claimed = self.workflow.claim_next(worker_id="alice", lease_seconds=60)
        self.assertEqual(claimed.run_id, approved.run_id)
        completed = self.workflow.transition_with_event(
            claimed.run_id, expected_version=claimed.version, to_state="succeeded",
            event_kind="task.completed", actor_id="alice",
            event_payload={"result": "ok"}, result={"status": "ok"},
            expected_lease_owner="alice",
        )
        if register_evidence:
            self.workflow.append_task_event(
                completed.run_id, kind="task.evidence.registered", actor_id="gate-worker",
                payload={
                    "reference": "e" * 32, "sha256": "a" * 64,
                    "media_type": "text/plain", "size_bytes": 12,
                },
                expected_version=completed.version,
            )
        return self.workflow.get(completed.run_id)

    def test_create_is_idempotent_and_owner_plan_bound(self):
        again = self.missions.create(
            mission_id="mission-1", plan_id="plan-1", owner_id="alice", plan=self.plan,
            initial_decision_digest="a" * 64,
        )
        self.assertEqual(again.version, 1)
        self.assertEqual(again.plan_id, "plan-1")
        with self.assertRaises(MissionConflict):
            self.missions.create(
                mission_id="mission-1", plan_id="plan-1", owner_id="alice", plan=self.plan,
                initial_decision_digest="b" * 64,
            )
        with self.assertRaises(MissionConflict):
            self.missions.create(
                mission_id="mission-1", plan_id="plan-other", owner_id="alice", plan=self.plan,
                initial_decision_digest="a" * 64,
            )
        with self.assertRaises(PermissionError):
            self.missions.get(mission_id="mission-1", owner_id="bob")

    def test_plan_rejects_cycles_and_unknown_dependencies(self):
        cyclic = {"subtasks": [
            {"subtask_id": "a", "executor_agent_id": "coder", "dependencies": ["b"]},
            {"subtask_id": "b", "executor_agent_id": "coder", "dependencies": ["a"]},
        ]}
        with self.assertRaises(ValueError):
            self.missions.create(mission_id="cycle", plan_id="p", owner_id="alice", plan=cyclic)
        unknown = {"subtasks": [
            {"subtask_id": "a", "executor_agent_id": "coder", "dependencies": ["missing"]},
        ]}
        with self.assertRaises(ValueError):
            self.missions.create(mission_id="unknown", plan_id="p", owner_id="alice", plan=unknown)

    def test_task_link_requires_owner_and_completed_dependencies(self):
        task = self.create_task()
        with self.assertRaises(MissionConflict):
            self.missions.link_task(
                mission_id="mission-1", owner_id="alice", subtask_id="review", task_id=task.run_id,
            )
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=task.run_id,
        )
        linked_version = self.missions.get(mission_id="mission-1", owner_id="alice").version
        # Simulate a caller retrying after the link committed but its response was lost.
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=task.run_id,
        )
        self.assertEqual(
            self.missions.get(mission_id="mission-1", owner_id="alice").version,
            linked_version,
        )
        self.complete_task(task)
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=task.run_id,
        )
        current = self.missions.get(mission_id="mission-1", owner_id="alice")
        self.assertEqual(current.version, 3)
        with self.assertRaises(PermissionError):
            self.missions.link_task(
                mission_id="mission-1", owner_id="bob", subtask_id="review", task_id=task.run_id,
            )

    def test_recovers_task_success_after_mission_update_crash_idempotently(self):
        task = self.create_task()
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=task.run_id,
        )

        # Simulate a process crash after the workflow transaction committed,
        # but before the mission aggregate reflected the terminal task state.
        self.complete_task(task)
        lagging = self.missions.get(mission_id="mission-1", owner_id="alice")
        self.assertEqual(lagging.version, 2)

        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=task.run_id,
        )
        recovered = self.missions.get(mission_id="mission-1", owner_id="alice")
        self.assertEqual(recovered.version, 3)

        # Recovery retries must be safe after a lost response or worker restart.
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=task.run_id,
        )
        replayed = self.missions.get(mission_id="mission-1", owner_id="alice")
        self.assertEqual(replayed.version, 3)

    def test_task_success_recovery_rejects_unauthorized_wrong_and_unlinked_tasks(self):
        linked = self.create_task("linked")
        unlinked = self.create_task("unlinked")
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=linked.run_id,
        )
        self.complete_task(linked, "linked")
        self.complete_task(unlinked, "unlinked")

        with self.assertRaises(PermissionError):
            self.missions.mark_source_task_succeeded(
                owner_id="bob", mission_id="mission-1", subtask_id="build", task_id=linked.run_id,
            )
        with self.assertRaises(PermissionError):
            self.missions.mark_source_task_succeeded(
                owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=unlinked.run_id,
            )
        self.assertEqual(self.missions.get(mission_id="mission-1", owner_id="alice").version, 2)

    def test_task_success_recovery_rejects_running_workflow_task(self):
        task = self.create_task()
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=task.run_id,
        )
        approved = self.workflow.approve(
            task.run_id, actor_id="alice", session_id="session-running",
            expected_version=task.version,
        )
        claimed = self.workflow.claim_next(worker_id="alice", lease_seconds=60)
        self.assertEqual(claimed.run_id, approved.run_id)

        with self.assertRaises(MissionConflict):
            self.missions.mark_source_task_succeeded(
                owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=task.run_id,
            )
        self.assertEqual(self.missions.get(mission_id="mission-1", owner_id="alice").version, 2)


    def test_task_success_recovery_requires_registered_evidence(self):
        task = self.workflow.create(
            idempotency_key="missing-evidence", workflow_name="agent-coder-build",
            definition=[{"name": "execute", "action": "emit", "argument": "run",
                         "requires_approval": True}],
            owner_id="alice", agent_execution_spec_id="coder-spec",
            agent_execution_spec_sha256="a" * 64,
        )
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice",
            subtask_id="build", task_id=task.run_id,
        )
        approved = self.workflow.approve(
            task.run_id, actor_id="alice", session_id="missing-evidence-session",
            expected_version=task.version,
        )
        claimed = self.workflow.claim_next_executable(
            worker_id="alice", spec_validator=lambda spec_id, digest: (True, False),
        )
        self.assertEqual(claimed.run_id, approved.run_id)
        completed = self.workflow.transition_with_event(
            claimed.run_id, expected_version=claimed.version, to_state="succeeded",
            event_kind="task.completed", actor_id="alice",
            event_payload={"result": "ok"}, result={"status": "ok"},
            expected_lease_owner="alice",
        )
        with self.assertRaises(MissionConflict):
            self.missions.mark_source_task_succeeded(
                owner_id="alice", mission_id="mission-1",
                subtask_id="build", task_id=task.run_id,
            )
        self.assertEqual(
            self.missions.list_subtasks(mission_id="mission-1", owner_id="alice")[0]["state"],
            "running",
        )

    def test_task_success_recovery_rejects_failed_workflow_task(self):
        task = self.create_task("failed-task")
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=task.run_id,
        )
        approved = self.workflow.approve(
            task.run_id, actor_id="alice", session_id="session-failed-task",
            expected_version=task.version,
        )
        claimed = self.workflow.claim_next(worker_id="alice", lease_seconds=60)
        self.assertEqual(claimed.run_id, approved.run_id)
        self.workflow.transition_with_event(
            claimed.run_id, expected_version=claimed.version, to_state="failed",
            event_kind="task.failed", actor_id="alice",
            event_payload={"reason": "execution failed"}, error_code="execution_failed",
            expected_lease_owner="alice",
        )

        with self.assertRaises(MissionConflict):
            self.missions.mark_source_task_succeeded(
                owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=task.run_id,
            )
        self.assertEqual(self.missions.get(mission_id="mission-1", owner_id="alice").version, 2)

    def test_successor_reconciliation_is_versioned_and_idempotent(self):
        task = self.create_task()
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=task.run_id,
        )
        self.complete_task(task)
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=task.run_id,
        )
        first = self.missions.reconcile_successor(
            owner_id="alice", mission_id="mission-1", plan_id="plan-1", subtask_id="build",
            expected_version=3, predecessor_decision_digest="a" * 64,
            successor_decision_digest="b" * 64, idempotency_key="decision-b", outcome="verified",
        )
        self.assertTrue(first.applied)
        self.assertEqual(first.new_version, 4)
        replay = self.missions.reconcile_successor(
            owner_id="alice", mission_id="mission-1", plan_id="plan-1", subtask_id="build",
            expected_version=3, predecessor_decision_digest="a" * 64,
            successor_decision_digest="b" * 64, idempotency_key="decision-b", outcome="verified",
        )
        self.assertFalse(replay.applied)
        self.assertEqual(replay.new_version, 4)

        # A different owner cannot reuse a globally unique key and learn
        # whether the original key belongs to another mission.
        bob = MissionStore(
            self.workflow,
            authorize=lambda actor, action, resource: actor == "bob" and action in {"mission:create", "mission:review:reconcile"},
        )
        bob.create(
            mission_id="mission-bob", plan_id="plan-bob", owner_id="bob",
            plan={"subtasks": [{"subtask_id": "work", "executor_agent_id": "coder"}]},
        )
        with self.assertRaises(MissionConflict):
            bob.reconcile_successor(
                owner_id="bob", mission_id="mission-bob", plan_id="plan-bob", subtask_id="work",
                expected_version=1, predecessor_decision_digest="a" * 64,
                successor_decision_digest="b" * 64, idempotency_key="decision-b", outcome="verified",
            )

        with self.assertRaises(MissionConflict):
            self.missions.reconcile_successor(
                owner_id="alice", mission_id="mission-1", plan_id="plan-1", subtask_id="build",
                expected_version=2, predecessor_decision_digest="a" * 64,
                successor_decision_digest="c" * 64, idempotency_key="decision-b", outcome="verified",
            )
        self.assertEqual(self.missions.get(mission_id="mission-1", owner_id="alice").version, 4)

    def test_reconciliation_rejects_stale_version_and_wrong_predecessor(self):
        task = self.create_task()
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=task.run_id,
        )
        self.complete_task(task)
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=task.run_id,
        )
        args = dict(
            owner_id="alice", mission_id="mission-1", plan_id="plan-1", subtask_id="build",
            expected_version=2, predecessor_decision_digest="a" * 64,
            successor_decision_digest="b" * 64, idempotency_key="stale", outcome="verified",
        )
        with self.assertRaises(MissionConflict):
            self.missions.reconcile_successor(**args)
        args["expected_version"] = 3
        args["predecessor_decision_digest"] = "c" * 64
        with self.assertRaises(MissionConflict):
            self.missions.reconcile_successor(**args)


    def test_concurrent_reconciliations_have_one_cas_winner(self):
        task = self.create_task()
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=task.run_id,
        )
        self.complete_task(task)
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="mission-1", subtask_id="build", task_id=task.run_id,
        )
        barrier = threading.Barrier(2)
        results, errors = [], []

        def reconcile(digest, key):
            try:
                barrier.wait(timeout=3)
                results.append(self.missions.reconcile_successor(
                    owner_id="alice", mission_id="mission-1", plan_id="plan-1", subtask_id="build",
                    expected_version=3, predecessor_decision_digest="a" * 64,
                    successor_decision_digest=digest, idempotency_key=key, outcome="verified",
                ))
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=reconcile, args=("b" * 64, "decision-b")),
            threading.Thread(target=reconcile, args=("c" * 64, "decision-c")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], MissionConflict)
        self.assertEqual(self.missions.get(mission_id="mission-1", owner_id="alice").version, 4)

    def test_reconciliation_requires_source_task_success(self):
        run = self.workflow.create(
            idempotency_key="queued", workflow_name="coding",
            definition=[{"name": "execute", "action": "emit", "argument": "run", "requires_approval": True}],
            owner_id="alice",
        )
        self.missions.link_task(
            mission_id="mission-1", owner_id="alice", subtask_id="build", task_id=run.run_id,
        )
        with self.assertRaises(MissionConflict):
            self.missions.reconcile_successor(
                owner_id="alice", mission_id="mission-1", plan_id="plan-1", subtask_id="build",
                expected_version=2, predecessor_decision_digest="a" * 64,
                successor_decision_digest="b" * 64, idempotency_key="not-succeeded", outcome="verified",
            )


if __name__ == "__main__":
    unittest.main()
