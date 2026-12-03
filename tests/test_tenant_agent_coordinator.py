"""Tests for tenant-scoped approval-gated delegation coordination."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from automation.task_ownership import TaskOwnerContext
from automation.tenant_agent_coordinator import TenantAgentCoordinator
from automation.tenant_agent_plan_store import TenantAgentPlanStore
from automation.tenant_workflow_store import TenantWorkflowRunStore
from automation.workflow_store import WorkflowConflict, WorkflowRunStore


class TenantAgentCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.owner = TaskOwnerContext("tenant-a", "principal-a")
        self.task_store = TenantWorkflowRunStore(
            WorkflowRunStore(str(root / "workflow.sqlite3"))
        )
        self.plan_store = TenantAgentPlanStore(
            root / "plans.sqlite3",
            authorize=lambda actor, action, resource: actor in {
                "planner-service", "principal-a"
            },
        )
        self.coordinator = TenantAgentCoordinator(
            self.plan_store, self.task_store,
            owner=self.owner,
            service_actor_id="planner-service",
            authorize=lambda actor, action, resource: actor == "planner-service" or (actor == "principal-a" and action == "agent:approve"),
            agent_by_capability={"research": "researcher", "writing": "writer"},
            evaluator=lambda plan, subtask, task, events: (
                isinstance(task.result, dict) and task.result.get("reviewed") is True
                and any(event.kind == "task.completed" for event in events)
            ),
            evaluator_id="test-independent-evaluator",
            evaluator_version="1",
        )
        self.specs = [
            {
                "subtask_id": "research",
                "description": "Collect source material",
                "required_capabilities": ["research"],
                "depends_on": [],
                "requires_approval": True,
            },
            {
                "subtask_id": "write",
                "description": "Write from verified research",
                "required_capabilities": ["writing"],
                "depends_on": ["research"],
                "requires_approval": True,
            },
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def test_submit_materializes_only_dependency_roots_and_requires_approval(self):
        plan = self.coordinator.submit(
            idempotency_key="goal-1", subtasks=self.specs
        )
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        write = next(item for item in plan.subtasks if item.subtask_id == "write")
        self.assertIsNotNone(research.task_id)
        self.assertEqual(research.status, "queued")
        self.assertIsNone(write.task_id)
        self.assertEqual(write.status, "pending")
        task = self.task_store.get(owner=self.owner, run_id=research.task_id)
        self.assertEqual(task.run.state, "queued")
        self.assertTrue(task.run.definition[0]["requires_approval"])
        self.assertIsNone(self.task_store.claim_next(
            owner=self.owner, worker_id="worker-a"
        ))

    def test_owner_approval_is_required_before_worker_claim(self):
        plan = self.coordinator.submit(
            idempotency_key="goal-approval", subtasks=self.specs
        )
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        approved = self.coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="research",
            actor_id="principal-a",
            session_id="authenticated-session",
            expected_task_version=0,
        )
        self.assertEqual(approved.run.approved_by, "principal-a")
        claimed = self.task_store.claim_next(
            owner=self.owner, worker_id="worker-a"
        )
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.run.run_id, research.task_id)

    def test_plan_replay_does_not_duplicate_root_task(self):
        first = self.coordinator.submit(
            idempotency_key="goal-replay", subtasks=self.specs
        )
        second = self.coordinator.submit(
            idempotency_key="goal-replay", subtasks=self.specs
        )
        self.assertEqual(first.plan_id, second.plan_id)
        self.assertEqual(
            first.subtasks[0].task_id,
            second.subtasks[0].task_id,
        )
        self.assertEqual(len(self.task_store.list(owner=self.owner)), 1)

    def test_agent_route_must_cover_all_required_capabilities(self):
        unsupported = [{
            "subtask_id": "mixed",
            "description": "Do two specialist jobs",
            "required_capabilities": ["research", "writing"],
            "depends_on": [],
            "requires_approval": True,
        }]
        with self.assertRaises(ValueError):
            self.coordinator.submit(
                idempotency_key="mixed-route", subtasks=unsupported
            )

    def test_reconciliation_does_not_treat_worker_success_as_verification(self):
        plan = self.coordinator.submit(
            idempotency_key="goal-reconcile", subtasks=self.specs
        )
        root_task = plan.subtasks[0].task_id
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="session", expected_task_version=0,
        )
        claimed = self.task_store.claim_next(
            owner=self.owner, worker_id="worker-a"
        )
        self.task_store.finish(
            owner=self.owner, run_id=root_task, worker_id="worker-a",
            expected_version=claimed.run.version, state="succeeded",
            actor_id="worker-a", result={"output": "unverified text"},
        )
        refreshed = self.coordinator.refresh_task_states(plan_id=plan.plan_id)
        research = next(item for item in refreshed.subtasks if item.subtask_id == "research")
        write = next(item for item in refreshed.subtasks if item.subtask_id == "write")
        self.assertEqual(research.status, "running")
        self.assertIsNone(write.task_id)


    def test_verified_receipt_releases_dependent_task_but_keeps_approval_gate(self):
        plan = self.coordinator.submit(
            idempotency_key="goal-verified-chain", subtasks=self.specs
        )
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="session-verified",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(
            owner=self.owner, worker_id="worker-verified"
        )
        self.assertEqual(claimed.run.run_id, research.task_id)
        self.task_store.finish(
            owner=self.owner, run_id=research.task_id,
            worker_id="worker-verified", expected_version=claimed.run.version,
            state="succeeded", actor_id="worker-verified",
            result={"reviewed": True, "output": "evidence-backed research"},
        )
        verified, receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research"
        )
        self.assertTrue(receipt.accepted)
        self.assertEqual(receipt.task_id, research.task_id)
        self.assertEqual(
            next(item for item in verified.subtasks if item.subtask_id == "research").status,
            "succeeded",
        )
        writing = next(item for item in verified.subtasks if item.subtask_id == "write")
        self.assertIsNotNone(writing.task_id)
        downstream = self.task_store.get(owner=self.owner, run_id=writing.task_id)
        self.assertTrue(downstream.run.definition[0]["requires_approval"])
        self.assertEqual(downstream.run.state, "queued")

    def test_rejected_verification_does_not_release_dependent_task(self):
        plan = self.coordinator.submit(
            idempotency_key="goal-rejected-chain", subtasks=self.specs
        )
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="session-rejected",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(owner=self.owner, worker_id="worker-rejected")
        self.task_store.finish(
            owner=self.owner, run_id=research.task_id,
            worker_id="worker-rejected", expected_version=claimed.run.version,
            state="succeeded", actor_id="worker-rejected",
            result={"reviewed": False, "output": "unacceptable"},
        )
        rejected, receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research"
        )
        self.assertFalse(receipt.accepted)
        self.assertEqual(
            next(item for item in rejected.subtasks if item.subtask_id == "research").status,
            "failed",
        )
        self.assertIsNone(
            next(item for item in rejected.subtasks if item.subtask_id == "write").task_id
        )

        # A replay may produce a different in-memory evaluator answer, but
        # the immutable receipt for this evaluator version and evidence is
        # authoritative. A changed answer must not release dependent work.
        self.coordinator.evaluator = lambda *args: True
        replayed, replay_receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research"
        )
        self.assertFalse(replay_receipt.accepted)
        self.assertEqual(
            next(item for item in replayed.subtasks if item.subtask_id == "research").status,
            "failed",
        )
        self.assertIsNone(
            next(item for item in replayed.subtasks if item.subtask_id == "write").task_id
        )

    def test_service_actor_cannot_impersonate_owner_approval(self):
        plan = self.coordinator.submit(idempotency_key="spoof-approval", subtasks=self.specs)
        with self.assertRaises(PermissionError):
            self.coordinator.approve_subtask(
                plan_id=plan.plan_id, subtask_id="research",
                actor_id="planner-service", session_id="forged-session",
                expected_task_version=0,
            )


    def test_evidence_mutation_during_evaluation_rejects_receipt(self):
        plan = self.coordinator.submit(
            idempotency_key="goal-evidence-race", subtasks=self.specs
        )
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="session-race",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(owner=self.owner, worker_id="worker-race")
        self.task_store.finish(
            owner=self.owner, run_id=research.task_id,
            worker_id="worker-race", expected_version=claimed.run.version,
            state="succeeded", actor_id="worker-race",
            result={"reviewed": True, "output": "original"},
        )

        def mutating_evaluator(plan, subtask, task, events):
            # Simulate a concurrent writer changing persisted evidence after
            # the coordinator's first snapshot but before receipt persistence.
            with self.task_store._store._connect() as db:
                db.execute(
                    "UPDATE workflow_runs SET result_json=? WHERE run_id=?",
                    ('{"reviewed":true,"output":"tampered"}', task.run_id),
                )
            return True

        self.coordinator.evaluator = mutating_evaluator
        with self.assertRaises(WorkflowConflict):
            self.coordinator.verify_subtask(
                plan_id=plan.plan_id, subtask_id="research"
            )
        current = self.plan_store.get(
            owner=self.owner, actor_id="planner-service", plan_id=plan.plan_id
        )
        self.assertEqual(
            next(item for item in current.subtasks if item.subtask_id == "research").status,
            "running",
        )
        self.assertIsNone(
            next(item for item in current.subtasks if item.subtask_id == "write").task_id
        )

    def test_verification_receipt_replay_is_idempotent(self):
        plan = self.coordinator.submit(
            idempotency_key="goal-verification-replay", subtasks=self.specs
        )
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="session-replay",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(owner=self.owner, worker_id="worker-replay")
        self.task_store.finish(
            owner=self.owner, run_id=research.task_id,
            worker_id="worker-replay", expected_version=claimed.run.version,
            state="succeeded", actor_id="worker-replay",
            result={"reviewed": True, "output": "stable"},
        )
        first_plan, first_receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research"
        )
        replay_plan, replay_receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research"
        )
        self.assertEqual(first_receipt.receipt_id, replay_receipt.receipt_id)
        self.assertEqual(first_plan.version, replay_plan.version)
        self.assertTrue(replay_receipt.accepted)



    def test_crash_after_task_creation_recovers_by_idempotency_key(self):
        original_set_task = self.plan_store.set_task
        calls = {"count": 0}

        def fail_once_after_task_creation(**kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated process crash before plan binding")
            return original_set_task(**kwargs)

        self.plan_store.set_task = fail_once_after_task_creation
        with self.assertRaisesRegex(RuntimeError, "simulated process crash"):
            self.coordinator.submit(
                idempotency_key="goal-crash-recovery", subtasks=self.specs
            )

        # The task transaction committed but the plan binding did not. A new
        # invocation must retrieve the same task via its tenant-scoped
        # idempotency key rather than create a duplicate.
        self.plan_store.set_task = original_set_task
        recovered = self.coordinator.submit(
            idempotency_key="goal-crash-recovery", subtasks=self.specs
        )
        research = next(item for item in recovered.subtasks if item.subtask_id == "research")
        self.assertIsNotNone(research.task_id)
        tasks = self.task_store.list(owner=self.owner)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].run.run_id, research.task_id)
        self.assertEqual(
            tasks[0].run.idempotency_key,
            self.coordinator._task_key(recovered.plan_id, "research"),
        )


    def test_restart_recovery_materializes_after_verification_receipt_commit(self):
        plan = self.coordinator.submit(
            idempotency_key="goal-recovery-after-receipt", subtasks=self.specs
        )
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="session-recovery",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(owner=self.owner, worker_id="worker-recovery")
        self.task_store.finish(
            owner=self.owner, run_id=research.task_id,
            worker_id="worker-recovery", expected_version=claimed.run.version,
            state="succeeded", actor_id="worker-recovery",
            result={"reviewed": True, "output": "verified source material"},
        )

        original_materialize = self.coordinator.materialize_ready

        def crash_after_receipt(*, plan_id):
            raise RuntimeError("simulated crash after verification receipt")

        self.coordinator.materialize_ready = crash_after_receipt
        with self.assertRaisesRegex(RuntimeError, "after verification receipt"):
            self.coordinator.verify_subtask(
                plan_id=plan.plan_id, subtask_id="research"
            )

        # The receipt and succeeded plan state committed atomically, but the
        # dependent task was not created before the simulated process crash.
        persisted = self.plan_store.get(
            owner=self.owner, actor_id="planner-service", plan_id=plan.plan_id
        )
        self.assertEqual(
            next(item for item in persisted.subtasks if item.subtask_id == "research").status,
            "succeeded",
        )
        self.assertIsNone(
            next(item for item in persisted.subtasks if item.subtask_id == "write").task_id
        )
        self.coordinator.materialize_ready = original_materialize

        # A fresh coordinator instance represents a restarted service process.
        restarted = TenantAgentCoordinator(
            self.plan_store, self.task_store,
            owner=self.owner,
            service_actor_id="planner-service",
            authorize=lambda actor, action, resource: actor == "planner-service"
                or (actor == "principal-a" and action == "agent:approve"),
            agent_by_capability={"research": "researcher", "writing": "writer"},
            evaluator=self.coordinator.evaluator,
            evaluator_id="test-independent-evaluator",
            evaluator_version="1",
        )
        recovered = restarted.recover_plan(plan_id=plan.plan_id)
        write = next(item for item in recovered.subtasks if item.subtask_id == "write")
        self.assertIsNotNone(write.task_id)
        self.assertEqual(write.status, "queued")
        write_task = self.task_store.get(owner=self.owner, run_id=write.task_id)
        self.assertTrue(write_task.run.definition[0]["requires_approval"])
        self.assertIsNone(self.task_store.claim_next(
            owner=self.owner, worker_id="worker-must-wait-for-owner"
        ))
        self.assertEqual(len(self.task_store.list(owner=self.owner)), 2)



if __name__ == "__main__":
    unittest.main()
