import unittest

from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_specialist_worker import MissionSpecialistWorker
from automation.mission_worker_supervisor import MissionWorkerSupervisor
from test_mission_review_store import MissionReviewStoreFixture


class MissionWorkerSupervisorTests(MissionReviewStoreFixture, unittest.TestCase):
    def _mission_with_task(self, mission_id, *, approved=True):
        self.missions.create(
            mission_id=mission_id, plan_id=mission_id + "-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["analyze"],
            }]},
        )
        task = self.workflow.create(
            idempotency_key=mission_id + "-task",
            workflow_name="agent-researcher-analysis",
            definition=[{
                "name": "analysis", "action": "emit", "argument": "supplied material",
                "requires_approval": True,
            }],
            owner_id="alice",
        )
        self.missions.link_task(
            mission_id=mission_id, owner_id="alice",
            subtask_id="research", task_id=task.run_id,
        )
        if approved:
            task = self.workflow.approve(
                task.run_id, actor_id="alice", session_id="human-session",
                expected_version=task.version,
            )
        return task

    def _worker(self):
        return MissionSpecialistWorker(
            self.missions, self.runtime,
            specialist_id="researcher", worker_id="researcher-worker",
            service_actor_id="alice",
            handlers={"researcher": lambda value: "analysis: " + value},
            authorize_assignment=lambda *args: True,
            execute_bounded=lambda handler, argument, timeout: handler(argument),
        )

    def _supervisor(self):
        orchestration = MissionOrchestrationService(self.missions, self.runtime)
        return MissionWorkerSupervisor(
            self.missions, orchestration, {"researcher": self._worker()},
            authorize_supervision=lambda actor, mission: actor == "alice",
        )

    def test_cycle_executes_and_reconciles_successful_task(self):
        task = self._mission_with_task("supervised-success")
        report = self._supervisor().run_cycle(
            owner_id="alice", mission_id="supervised-success", max_tasks=5,
        )
        self.assertEqual(report["counts"]["attempted"], 1)
        self.assertEqual(report["counts"]["succeeded"], 1)
        self.assertEqual(report["counts"]["reconciled"], 1)
        self.assertEqual(report["mission_status"], "active")
        subtask = self.missions.list_subtasks(
            mission_id="supervised-success", owner_id="alice",
        )[0]
        self.assertEqual(subtask["state"], "succeeded")
        self.assertEqual(
            self.runtime.get(actor_id="alice", task_id=task.run_id).state, "succeeded"
        )

    def test_cycle_recovers_success_before_mission_reconciliation(self):
        task = self._mission_with_task("supervised-recovery")
        worker = self._worker()
        result = worker.run_once(owner_id="alice", mission_id="supervised-recovery")
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(
            self.missions.list_subtasks(
                mission_id="supervised-recovery", owner_id="alice",
            )[0]["state"],
            "running",
        )
        report = self._supervisor().run_cycle(
            owner_id="alice", mission_id="supervised-recovery",
        )
        self.assertEqual(report["counts"]["attempted"], 0)
        self.assertEqual(report["counts"]["reconciled"], 1)
        self.assertFalse(report["idle"])
        self.assertEqual(
            self.missions.list_subtasks(
                mission_id="supervised-recovery", owner_id="alice",
            )[0]["state"],
            "succeeded",
        )

    def test_unapproved_task_is_not_claimed(self):
        task = self._mission_with_task("supervised-unapproved", approved=False)
        report = self._supervisor().run_cycle(
            owner_id="alice", mission_id="supervised-unapproved",
        )
        self.assertTrue(report["idle"])
        self.assertEqual(
            self.runtime.get(actor_id="alice", task_id=task.run_id).state, "queued"
        )

    def test_supervision_authorization_fails_closed(self):
        self._mission_with_task("supervised-denied")
        orchestration = MissionOrchestrationService(self.missions, self.runtime)
        denied = MissionWorkerSupervisor(
            self.missions, orchestration, {"researcher": self._worker()},
            authorize_supervision=lambda *args: False,
        )
        with self.assertRaises(PermissionError):
            denied.run_cycle(owner_id="alice", mission_id="supervised-denied")

    def test_cooperative_stop_does_not_claim_work(self):
        task = self._mission_with_task("supervised-stop")
        report = self._supervisor().run_cycle(
            owner_id="alice", mission_id="supervised-stop",
            should_stop=lambda: True,
        )
        self.assertTrue(report["interrupted"])
        self.assertEqual(
            self.runtime.get(actor_id="alice", task_id=task.run_id).state, "queued"
        )


if __name__ == "__main__":
    unittest.main()
