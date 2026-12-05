"""Tests for the bounded JARVIS specialist delegation loop."""
import unittest
from types import SimpleNamespace

from automation.delegation_loop import DelegationLoop


class FakeCoordinator:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.calls = 0
        self.subtask_fields = {}

    def get_plan(self, *, actor_id, plan_id):
        return SimpleNamespace(subtasks=(SimpleNamespace(**{
            "status": "queued", "agent_id": "agent-test", "subtask_id": "subtask",
            "acceptance_criteria": (), "verification_status": "unverified",
            "semantic_review_status": "pending", **self.subtask_fields,
        }),))

    def advance(self, *, actor_id, plan_id):
        status = self.statuses[min(self.calls, len(self.statuses) - 1)]
        self.calls += 1
        return SimpleNamespace(subtasks=(SimpleNamespace(**{
            "status": status, "agent_id": "agent-test", "subtask_id": "subtask",
            "acceptance_criteria": (), "verification_status": "unverified",
            "semantic_review_status": "pending", **self.subtask_fields,
        }),))


class FakeWorker:
    def __init__(self, batches):
        self.batches = list(batches)
        self.calls = 0

    def run_concurrently(self, *, max_workers, max_tasks, allowed_workflow_names=None):
        self.last_allowed_workflow_names = allowed_workflow_names
        result = self.batches[min(self.calls, len(self.batches) - 1)]
        self.calls += 1
        return result


class DelegationLoopTests(unittest.TestCase):
    def test_awaiting_approval_is_not_auto_approved_or_executed(self):
        coordinator = FakeCoordinator(["awaiting_approval"])
        worker = FakeWorker([[SimpleNamespace(state="succeeded")]])
        result = DelegationLoop(coordinator, worker).run(actor_id="owner", plan_id="plan")
        self.assertEqual(result.stop_reason, "awaiting_approval")
        self.assertEqual(worker.calls, 0)

    def test_runs_bounded_work_and_reconciles_completion(self):
        coordinator = FakeCoordinator(["running", "succeeded"])
        worker = FakeWorker([[SimpleNamespace(state="succeeded")]])
        result = DelegationLoop(coordinator, worker).run(actor_id="owner", plan_id="plan")
        self.assertEqual(result.stop_reason, "all_tasks_succeeded_unverified")
        self.assertEqual(result.tasks_completed_this_run, 1)
        self.assertEqual(worker.calls, 1)
        self.assertEqual(worker.last_allowed_workflow_names, ("agent-agent-test-subtask",))

    def test_waits_for_independent_review_after_digest_verification(self):
        coordinator = FakeCoordinator(["succeeded"])
        coordinator.subtask_fields = {
            "acceptance_criteria": ("approved-criterion",),
            "verification_status": "verified",
            "semantic_review_status": "pending",
        }
        worker = FakeWorker([[]])
        result = DelegationLoop(coordinator, worker).run(actor_id="owner", plan_id="plan")
        self.assertEqual(result.stop_reason, "awaiting_independent_review")
        self.assertEqual(worker.calls, 0)

    def test_reports_verified_only_after_both_verification_gates(self):
        coordinator = FakeCoordinator(["succeeded"])
        coordinator.subtask_fields = {
            "acceptance_criteria": ("approved-criterion",),
            "verification_status": "verified",
            "semantic_review_status": "verified",
        }
        result = DelegationLoop(coordinator, FakeWorker([[]])).run(
            actor_id="owner", plan_id="plan",
        )
        self.assertEqual(result.stop_reason, "all_tasks_verified")

    def test_stops_when_no_worker_makes_progress(self):
        coordinator = FakeCoordinator(["running", "running"])
        worker = FakeWorker([[]])
        result = DelegationLoop(coordinator, worker).run(actor_id="owner", plan_id="plan")
        self.assertEqual(result.stop_reason, "no_progress")

    def test_iteration_limit_is_enforced(self):
        coordinator = FakeCoordinator(["running"])
        worker = FakeWorker([[SimpleNamespace(state="running")]])
        result = DelegationLoop(coordinator, worker).run(
            actor_id="owner", plan_id="plan", max_iterations=2,
        )
        self.assertEqual(result.stop_reason, "iteration_limit")
        self.assertEqual(result.iterations, 2)


    def test_queued_approval_required_task_waits_for_owner(self):
        coordinator = FakeCoordinator(["queued"])
        # Mark the plan task as requiring approval and already persisted.
        coordinator.get_plan = lambda **kwargs: SimpleNamespace(subtasks=(SimpleNamespace(
            status="queued", agent_id="agent-test", subtask_id="subtask",
            requires_approval=True, task_id="task-1",
        ),))
        coordinator.advance = lambda **kwargs: SimpleNamespace(subtasks=(SimpleNamespace(
            status="queued", agent_id="agent-test", subtask_id="subtask",
            requires_approval=True, task_id="task-1",
        ),))
        worker = FakeWorker([[SimpleNamespace(state="succeeded")]])
        result = DelegationLoop(coordinator, worker).run(actor_id="owner", plan_id="plan")
        self.assertEqual(result.stop_reason, "awaiting_approval")
        self.assertEqual(worker.calls, 0)

    def test_terminal_failure_is_not_reported_as_success(self):
        coordinator = FakeCoordinator(["failed"])
        result = DelegationLoop(coordinator, FakeWorker([[]])).run(
            actor_id="owner", plan_id="plan",
        )
        self.assertEqual(result.stop_reason, "finished_with_errors")

    def test_invalid_limits_are_rejected(self):
        with self.assertRaises(ValueError):
            DelegationLoop(FakeCoordinator(["running"]), FakeWorker([[]])).run(
                actor_id="owner", plan_id="plan", max_iterations=11,
            )


if __name__ == "__main__":
    unittest.main()
