import unittest

from automation.mission_orchestration import MissionOrchestrationService
from test_mission_review_store import MissionReviewStoreFixture


class MissionOrchestrationTests(MissionReviewStoreFixture, unittest.TestCase):
    def test_completed_mission_projection_is_read_only(self):
        service = MissionOrchestrationService(self.missions, self.runtime)
        before = self.missions.get(mission_id="review-mission", owner_id="alice")
        report = service.report(actor_id="alice", mission_id="review-mission")
        after = self.missions.get(mission_id="review-mission", owner_id="alice")
        self.assertEqual(report["counts"]["succeeded"], 1)
        self.assertEqual(report["ready_subtasks"], [])
        self.assertEqual(report["automatic_actions_taken"], 0)
        self.assertEqual(report["execution_mode"], "read_only_orchestration_projection")
        self.assertEqual(before.version, after.version)
        self.assertTrue(report["human_approval_required_for_consequential_actions"])

    def test_dependency_readiness_is_derived_from_authoritative_subtask_state(self):
        self.missions.create(
            mission_id="dependency-mission", plan_id="dependency-plan", owner_id="alice",
            plan={"subtasks": [
                {"subtask_id": "root", "executor_agent_id": "researcher",
                 "dependencies": [], "acceptance_criteria": ["research"]},
                {"subtask_id": "dependent", "executor_agent_id": "engineer",
                 "dependencies": ["root"], "acceptance_criteria": ["implement"]},
            ]},
        )
        service = MissionOrchestrationService(self.missions, self.runtime)
        report = service.report(actor_id="alice", mission_id="dependency-mission")
        by_id = {item["subtask_id"]: item for item in report["subtasks"]}
        self.assertEqual(by_id["root"]["orchestration_status"], "ready")
        self.assertEqual(by_id["dependent"]["orchestration_status"], "blocked")
        self.assertEqual(by_id["dependent"]["unmet_dependencies"], ["root"])
        self.assertEqual(report["ready_subtasks"], ["root"])

    def test_cross_owner_report_is_denied(self):
        service = MissionOrchestrationService(self.missions, self.runtime)
        with self.assertRaises((KeyError, PermissionError)):
            service.report(actor_id="bob", mission_id="review-mission")

    def test_constructor_rejects_competing_databases(self):
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            other = WorkflowRunStore(str(Path(directory) / "other.sqlite3"))
            runtime = TaskRuntime(other, authorize=lambda *args: True)
            with self.assertRaises(ValueError):
                MissionOrchestrationService(self.missions, runtime)


if __name__ == "__main__":
    unittest.main()
