import tempfile
import unittest
from pathlib import Path

from core.task_plan_recovery import TaskPlanRecoveryService
from yuki_agent_runtime import TaskStore


class TaskPlanRecoveryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite3")
        self.task = self.store.submit("agent", {}, approval_required=False)
        self.store.claim_next("worker-a")
        self.plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []}]}
        initial = self.store.initialize_task_plan(self.task["id"], "worker-a", self.plan)
        checkpoint = dict(initial["checkpoint"])
        checkpoint["pending_step_id"] = "publish"
        self.pending = self.store.save_checkpoint(
            self.task["id"], "worker-a", checkpoint,
            expected_version=initial["version"],
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_requires_authorization_before_verifying_or_resolving(self):
        calls = []
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: calls.append("authorize") or False,
            verify_outcome=lambda **_: calls.append("verify") or {
                "verified": True, "resolution": "confirmed_not_executed"
            },
        )
        with self.assertRaises(PermissionError):
            service.resolve(
                self.task["id"], "worker-a", self.plan, "publish",
                actor_id="operator-1",
                expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="incident-1",
            )
        self.assertEqual(calls, ["authorize"])
        current = self.store.get_checkpoint(self.task["id"], "worker-a")
        self.assertEqual(current["checkpoint"]["pending_step_id"], "publish")

    def test_stale_worker_is_rejected_before_authorization_or_verification(self):
        calls = []
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **_: calls.append("authorize") or True,
            verify_outcome=lambda **_: calls.append("verify") or {
                "verified": True, "resolution": "confirmed_not_executed"
            },
        )
        with self.assertRaisesRegex(ValueError, "not owned"):
            service.resolve(
                self.task["id"], "worker-stale", self.plan, "publish",
                actor_id="operator-1",
                expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="incident-stale",
            )
        self.assertEqual(calls, [])

    def test_requires_verified_matching_outcome(self):
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **kwargs: authorized_actors.append(kwargs["actor_id"]) or True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_completed",
                "step_result": {"status": "completed"},
            },
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            service.resolve(
                self.task["id"], "worker-a", self.plan, "publish",
                actor_id="operator-1",
                expected_version=self.pending["version"],
                resolution="confirmed_not_executed",
                resolution_reference="incident-2",
            )

    def test_verified_resolution_commits_through_store(self):
        authorized_actors = []
        service = TaskPlanRecoveryService(
            task_store=self.store,
            authorize=lambda **kwargs: authorized_actors.append(kwargs["actor_id"]) or True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_completed",
                "step_result": {"status": "completed", "external_id": "published-1"},
            },
        )
        result = service.resolve(
            self.task["id"], "worker-a", self.plan, "publish",
            actor_id="operator-1",
            expected_version=self.pending["version"],
            resolution="confirmed_completed",
            resolution_reference="incident-3",
        )
        self.assertEqual(authorized_actors, ["operator-1"])
        self.assertIsNone(result["checkpoint"]["pending_step_id"])
        self.assertEqual(
            result["checkpoint"]["working_state"]["task_plan_completed_step_ids"],
            ["publish"],
        )
        stored = result["checkpoint"]["working_state"]["task_plan_step_results"]["publish"]
        self.assertEqual(stored["result"]["external_id"], "published-1")
        self.assertEqual(stored["provenance"]["origin"], "operator_recovery")
        self.assertEqual(stored["provenance"]["trust"], "untrusted_data")
        self.assertEqual(stored["provenance"]["actor_id"], "operator-1")
        self.assertEqual(stored["provenance"]["resolution_reference"], "incident-3")


if __name__ == "__main__":
    unittest.main()
