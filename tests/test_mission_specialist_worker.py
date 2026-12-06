import unittest

from automation.mission_specialist_worker import MissionSpecialistWorker
from automation.mission_orchestration import MissionOrchestrationService
from test_mission_review_store import MissionReviewStoreFixture


class MissionSpecialistWorkerTests(MissionReviewStoreFixture, unittest.TestCase):
    def _queued_task(self, *, mission_id, specialist="researcher", name=None):
        task = self.runtime.enqueue(
            actor_id="alice",
            idempotency_key=f"worker-{mission_id}",
            name=name or f"agent-{specialist}-task",
            steps=[{
                "name": "work", "action": "emit", "argument": "analyze this",
                "requires_approval": True,
            }],
        )
        self.missions.link_task(
            mission_id=mission_id, owner_id="alice",
            subtask_id="research", task_id=task.task_id,
        )
        approved = self.workflow.approve(
            task.task_id, actor_id="alice",
            session_id="human-session", expected_version=task.version,
        )
        return self.runtime.get(actor_id="alice", task_id=approved.run_id)

    def _worker(self, handler=None, authorize=None):
        return MissionSpecialistWorker(
            self.missions, self.runtime,
            specialist_id="researcher",
            worker_id="researcher-worker",
            service_actor_id="alice",
            handlers={"researcher": handler or (lambda value: "completed: " + value)},
            authorize_assignment=authorize or (lambda *args: True),
            execute_bounded=lambda handler, argument, timeout: handler(argument),
        )

    def test_executes_only_exact_approved_task_linked_to_mission(self):
        self.missions.create(
            mission_id="worker-mission", plan_id="worker-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["analyze"],
            }]},
        )
        task = self._queued_task(mission_id="worker-mission")
        result = self._worker().run_once(owner_id="alice", mission_id="worker-mission")
        self.assertEqual(result.task_id, task.task_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.result["specialist"], "researcher")

    def test_does_not_claim_unapproved_mission_task(self):
        self.missions.create(
            mission_id="unapproved-mission", plan_id="unapproved-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["analyze"],
            }]},
        )
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="unapproved-worker",
            name="agent-researcher-task",
            steps=[{"name": "work", "action": "emit", "argument": "x", "requires_approval": True}],
        )
        self.missions.link_task(
            mission_id="unapproved-mission", owner_id="alice",
            subtask_id="research", task_id=task.task_id,
        )
        self.assertIsNone(self._worker().run_once(
            owner_id="alice", mission_id="unapproved-mission"
        ))
        self.assertEqual(
            self.runtime.get(actor_id="alice", task_id=task.task_id).state, "queued"
        )

    def test_assignment_authorization_fails_before_task_read_or_claim(self):
        self.missions.create(
            mission_id="denied-worker-mission", plan_id="denied-worker-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["analyze"],
            }]},
        )
        task = self._queued_task(mission_id="denied-worker-mission")
        worker = self._worker(authorize=lambda *args: False)
        with self.assertRaises(PermissionError):
            worker.run_once(owner_id="alice", mission_id="denied-worker-mission")
        self.assertEqual(
            self.runtime.get(actor_id="alice", task_id=task.task_id).state, "queued"
        )

    def test_capability_constrained_mission_task_is_not_claimed_by_text_worker(self):
        self.missions.create(
            mission_id="capability-worker-mission", plan_id="capability-worker-plan",
            owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["analyze"],
                "required_capabilities": ["research", "citation-management"],
            }]},
        )
        task = self._queued_task(mission_id="capability-worker-mission")
        self.assertIsNone(self._worker().run_once(
            owner_id="alice", mission_id="capability-worker-mission"
        ))
        self.assertEqual(
            self.runtime.get(actor_id="alice", task_id=task.task_id).state, "queued"
        )

    def test_wrong_specialist_identity_is_rejected_without_claim(self):
        self.missions.create(
            mission_id="wrong-specialist-mission", plan_id="wrong-specialist-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["analyze"],
            }]},
        )
        task = self._queued_task(
            mission_id="wrong-specialist-mission", name="agent-coding-task"
        )
        with self.assertRaises(PermissionError):
            self._worker().run_once(
                owner_id="alice", mission_id="wrong-specialist-mission"
            )
        self.assertEqual(
            self.runtime.get(actor_id="alice", task_id=task.task_id).state, "queued"
        )


    def test_atomic_claim_rechecks_dependencies_after_assignment_changes(self):
        self.missions.create(
            mission_id="dependency-recheck-mission", plan_id="dependency-recheck-plan",
            owner_id="alice",
            plan={"subtasks": [
                {
                    "subtask_id": "prep", "executor_agent_id": "researcher",
                    "dependencies": [], "acceptance_criteria": ["prepare"],
                },
                {
                    "subtask_id": "research", "executor_agent_id": "researcher",
                    "dependencies": ["prep"], "acceptance_criteria": ["analyze"],
                },
            ]},
        )
        predecessor = self.runtime.enqueue(
            actor_id="alice", idempotency_key="dependency-prep-task",
            name="agent-researcher-prep",
            steps=[{"name": "work", "action": "emit", "argument": "prepare", "requires_approval": True}],
        )
        self.missions.link_task(
            mission_id="dependency-recheck-mission", owner_id="alice",
            subtask_id="prep", task_id=predecessor.task_id,
        )
        self.workflow.approve(
            predecessor.task_id, actor_id="alice", session_id="human-session",
            expected_version=predecessor.version,
        )
        claimed = self.runtime.claim_task(
            actor_id="alice", task_id=predecessor.task_id, worker_id="seed-worker",
        )
        completed = self.runtime.complete(
            actor_id="alice", task_id=predecessor.task_id,
            expected_version=claimed.version, worker_id="seed-worker",
            result={"seed": "completed"},
        )
        self.assertEqual(completed.state, "succeeded")
        self.missions.mark_source_task_succeeded(
            owner_id="alice", mission_id="dependency-recheck-mission",
            subtask_id="prep", task_id=predecessor.task_id,
        )
        dependent = self.runtime.enqueue(
            actor_id="alice", idempotency_key="dependency-research-task",
            name="agent-researcher-dependent",
            steps=[{"name": "work", "action": "emit", "argument": "analyze", "requires_approval": True}],
        )
        self.missions.link_task(
            mission_id="dependency-recheck-mission", owner_id="alice",
            subtask_id="research", task_id=dependent.task_id,
        )
        self.workflow.approve(
            dependent.task_id, actor_id="alice", session_id="human-session",
            expected_version=dependent.version,
        )
        # Simulate a concurrent review invalidation after the worker's
        # readiness read but before its atomic database claim.
        original_claim = self.runtime.claim_mission_task

        def invalidate_then_claim(**kwargs):
            with self.missions._connect() as db:
                db.execute(
                    "UPDATE mission_subtasks SET state='needs_work' "
                    "WHERE mission_id=? AND subtask_id='prep'",
                    ("dependency-recheck-mission",),
                )
            return original_claim(**kwargs)

        self.runtime.claim_mission_task = invalidate_then_claim
        try:
            self.assertIsNone(self._worker().run_once(
                owner_id="alice", mission_id="dependency-recheck-mission",
            ))
        finally:
            self.runtime.claim_mission_task = original_claim
        self.assertEqual(
            self.runtime.get(actor_id="alice", task_id=dependent.task_id).state,
            "queued",
        )


if __name__ == "__main__":
    unittest.main()
