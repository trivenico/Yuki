"""Tests for tenant-owned delegation plan metadata isolation."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from automation.task_ownership import TaskOwnerContext
from automation.tenant_agent_plan_store import TenantAgentPlanStore, TenantAgentPlanError
from automation.workflow_store import WorkflowConflict


class TenantAgentPlanStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.owner_a = TaskOwnerContext("tenant-a", "principal-a")
        self.owner_b = TaskOwnerContext("tenant-b", "principal-b")
        self.store = TenantAgentPlanStore(
            Path(self.tmp.name) / "plans.sqlite3",
            authorize=lambda actor, action, resource: actor in {
                "principal-a", "principal-b", "planner-service"
            },
        )
        self.specs = [{
            "subtask_id": "research",
            "description": "Collect source evidence",
            "required_capabilities": ["research"],
            "depends_on": [],
            "requires_approval": True,
        }]

    def tearDown(self):
        self.tmp.cleanup()

    def create(self, owner=None, key="same-key"):
        return self.store.create(
            owner=owner or self.owner_a,
            actor_id="planner-service",
            idempotency_key=key,
            subtasks=self.specs,
        )

    def test_same_idempotency_key_isolated_by_tenant_and_principal(self):
        a = self.create(self.owner_a)
        b = self.create(self.owner_b)
        self.assertNotEqual(a.plan_id, b.plan_id)
        self.assertEqual(a.subtasks[0].subtask_id, b.subtasks[0].subtask_id)
        self.assertEqual(self.store.get(
            owner=self.owner_a, actor_id="principal-a", plan_id=a.plan_id
        ).tenant_id, "tenant-a")
        with self.assertRaises(KeyError):
            self.store.get(owner=self.owner_b, actor_id="principal-b", plan_id=a.plan_id)

    def test_idempotent_replay_and_payload_conflict(self):
        first = self.create()
        replay = self.create()
        self.assertEqual(first.plan_id, replay.plan_id)
        changed = [{
            **self.specs[0],
            "description": "Different source evidence",
        }]
        with self.assertRaises(WorkflowConflict):
            self.store.create(
                owner=self.owner_a, actor_id="planner-service",
                idempotency_key="same-key", subtasks=changed,
            )

    def test_tenant_plan_requires_explicit_approval(self):
        unsafe = [{**self.specs[0], "requires_approval": False}]
        with self.assertRaises(TenantAgentPlanError):
            self.store.create(
                owner=self.owner_a, actor_id="planner-service",
                idempotency_key="no-approval", subtasks=unsafe,
            )

    def test_dependency_graph_rejects_cycles_and_unknown_ids(self):
        cyclic = [
            {**self.specs[0], "depends_on": ["write"]},
            {
                "subtask_id": "write", "description": "Write report",
                "required_capabilities": ["writing"],
                "depends_on": ["research"], "requires_approval": True,
            },
        ]
        with self.assertRaises(TenantAgentPlanError):
            self.store.create(
                owner=self.owner_a, actor_id="planner-service",
                idempotency_key="cycle", subtasks=cyclic,
            )
        unknown = [{**self.specs[0], "depends_on": ["missing"]}]
        with self.assertRaises(TenantAgentPlanError):
            self.store.create(
                owner=self.owner_a, actor_id="planner-service",
                idempotency_key="unknown", subtasks=unknown,
            )

    def test_plan_revision_proposal_is_immutable_and_requires_trusted_session(self):
        plan = self.create(key="append-only-revision")
        proposal = self.store.create_plan_revision_proposal(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, expected_plan_version=plan.version,
            additions=[{
                "subtask_id": "synthesis",
                "description": "Synthesize verified material",
                "required_capabilities": ["writing"],
                "depends_on": [],
                "requires_approval": True,
            }],
        )
        self.assertEqual(proposal.expected_plan_version, plan.version)
        self.assertEqual(len(self.store.get(
            owner=self.owner_a, actor_id="planner-service", plan_id=plan.plan_id
        ).subtasks), 1)
        with self.assertRaises(PermissionError):
            self.store.approve_plan_revision(
                owner=self.owner_a, actor_id="principal-a",
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
                session_id="caller-invented-session",
            )
        with self.assertRaises(PermissionError):
            self.store.apply_approved_plan_revision(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
            )
        listed = self.store.list_plan_revision_proposals(
            owner=self.owner_a, actor_id="planner-service", plan_id=plan.plan_id,
        )
        self.assertEqual(listed[0].proposal_id, proposal.proposal_id)
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE tenant_agent_revision_proposals SET additions_json='[]' WHERE proposal_id=?",
                    (proposal.proposal_id,),
                )



    def test_revision_proposal_budget_is_transactional_and_idempotent(self):
        self.store = TenantAgentPlanStore(
            Path(self.tmp.name) / "budget.sqlite3",
            authorize=lambda actor, action, resource: actor in {
                "principal-a", "principal-b", "planner-service"
            },
            max_revision_proposals=1,
        )
        plan = self.create(key="revision-proposal-budget")
        first_addition = [{
            "subtask_id": "followup-one",
            "description": "First bounded follow-up",
            "required_capabilities": ["research"],
            "depends_on": [],
            "requires_approval": True,
        }]
        first = self.store.create_plan_revision_proposal(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, expected_plan_version=plan.version,
            additions=first_addition,
        )
        replay = self.store.create_plan_revision_proposal(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, expected_plan_version=plan.version,
            additions=first_addition,
        )
        self.assertEqual(replay.proposal_id, first.proposal_id)
        with self.assertRaises(TenantAgentPlanError):
            self.store.create_plan_revision_proposal(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, expected_plan_version=plan.version,
                additions=[{
                    "subtask_id": "followup-two",
                    "description": "Second follow-up must be bounded out",
                    "required_capabilities": ["research"],
                    "depends_on": [],
                    "requires_approval": True,
                }],
            )
        proposals = self.store.list_plan_revision_proposals(
            owner=self.owner_a, actor_id="planner-service", plan_id=plan.plan_id,
        )
        self.assertEqual([item.proposal_id for item in proposals], [first.proposal_id])

    def test_revision_proposal_budget_is_immutable_across_store_instances(self):
        path = Path(self.tmp.name) / "policy.sqlite3"
        TenantAgentPlanStore(
            path, authorize=lambda actor, action, resource: True,
            max_revision_proposals=2,
        )
        with self.assertRaises(ValueError):
            TenantAgentPlanStore(
                path, authorize=lambda actor, action, resource: True,
                max_revision_proposals=3,
            )

    def test_plan_revision_proposal_rejected_after_plan_version_changes(self):
        self.store.authorize_owner_session = lambda actor, session, action, resource: (
            actor == "principal-a" and bool(session)
        )
        plan = self.create(key="stale-revision-proposal")
        proposal = self.store.create_plan_revision_proposal(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, expected_plan_version=plan.version,
            additions=[{
                "subtask_id": "followup",
                "description": "Follow up after verified work",
                "required_capabilities": ["research"],
                "depends_on": [],
                "requires_approval": True,
            }],
        )
        self.store.approve_plan_revision(
            owner=self.owner_a, actor_id="principal-a",
            plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
            session_id="owner-session",
        )
        bound = self.store.set_task(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            task_id="task-research", status="queued",
            expected_version=plan.version,
        )
        advanced = self.store.update_status(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            status="running", expected_version=bound.version,
        )
        with self.assertRaises(WorkflowConflict):
            self.store.apply_approved_plan_revision(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
            )
        current = self.store.get(
            owner=self.owner_a, actor_id="planner-service", plan_id=plan.plan_id,
        )
        self.assertEqual(current.version, advanced.version)
        self.assertEqual(len(current.subtasks), 1)

    def test_concurrent_plan_revision_application_converges_idempotently(self):
        self.store.authorize_owner_session = lambda actor, session, action, resource: (
            actor == "principal-a" and bool(session)
        )
        plan = self.create(key="concurrent-revision-apply")
        proposal = self.store.create_plan_revision_proposal(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, expected_plan_version=plan.version,
            additions=[{
                "subtask_id": "followup",
                "description": "Additional bounded work",
                "required_capabilities": ["research"],
                "depends_on": [],
                "requires_approval": True,
            }],
        )
        self.store.approve_plan_revision(
            owner=self.owner_a, actor_id="principal-a",
            plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
            session_id="owner-session",
        )
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def apply():
            try:
                barrier.wait(timeout=5)
                results.append(self.store.apply_approved_plan_revision(
                    owner=self.owner_a, actor_id="planner-service",
                    plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
                ))
            except Exception as exc:
                errors.append(exc)

        workers = [threading.Thread(target=apply) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].version, results[1].version)
        current = self.store.get(
            owner=self.owner_a, actor_id="planner-service", plan_id=plan.plan_id,
        )
        self.assertEqual(len(current.subtasks), 2)
        self.assertEqual(
            [item.subtask_id for item in current.subtasks].count("followup"), 1,
        )

    def test_plan_revision_rejects_existing_unfinished_dependencies(self):
        plan = self.create(key="revision-unfinished-dependency")
        with self.assertRaises(WorkflowConflict):
            self.store.create_plan_revision_proposal(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, expected_plan_version=plan.version,
                additions=[{
                    "subtask_id": "followup",
                    "description": "Use prior task output",
                    "required_capabilities": ["research"],
                    "depends_on": ["research"],
                    "requires_approval": True,
                }],
            )

    def test_task_binding_and_status_updates_are_versioned(self):
        plan = self.create()
        bound = self.store.set_task(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            task_id="owned-task-1", status="queued",
            expected_version=plan.version,
        )
        self.assertEqual(bound.version, plan.version + 1)
        self.assertEqual(bound.subtasks[0].task_id, "owned-task-1")
        with self.assertRaises(WorkflowConflict):
            self.store.set_task(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, subtask_id="research",
                task_id="owned-task-2", status="queued",
                expected_version=plan.version,
            )
        running = self.store.update_status(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            status="running", expected_version=bound.version,
        )
        with self.assertRaises(ValueError):
            self.store.update_status(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, subtask_id="research",
                status="succeeded", expected_version=running.version,
            )
        digest = hashlib.sha256(b"evidence").hexdigest()
        completed, receipt = self.store.record_verification(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            task_id="owned-task-1", task_version=7,
            evaluator_id="independent-evaluator", evaluator_version="v1",
            evidence_digest=digest, accepted=True,
            expected_plan_version=running.version,
        )
        self.assertEqual(completed.subtasks[0].status, "succeeded")
        self.assertTrue(receipt.accepted)
        self.assertEqual(receipt.task_version, 7)
        replay_plan, replay_receipt = self.store.record_verification(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            task_id="owned-task-1", task_version=7,
            evaluator_id="independent-evaluator", evaluator_version="v1",
            evidence_digest=digest, accepted=True,
            expected_plan_version=running.version,
        )
        self.assertEqual(replay_receipt.receipt_id, receipt.receipt_id)
        self.assertEqual(replay_plan.version, completed.version)
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE tenant_agent_verification_receipts SET accepted=0 WHERE receipt_id=?",
                    (receipt.receipt_id,),
                )

    def test_final_plan_result_requires_accepted_receipt_and_is_immutable(self):
        plan = self.create(key="final-result")
        bound = self.store.set_task(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            task_id="owned-task-final", status="queued",
            expected_version=plan.version,
        )
        running = self.store.update_status(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            status="running", expected_version=bound.version,
        )
        evidence_digest = hashlib.sha256(b"verified evidence").hexdigest()
        result = {
            "schema_version": 1,
            "plan_id": plan.plan_id,
            "subtasks": [{
                "subtask_id": "research",
                "task_id": "owned-task-final",
                "task_version": 9,
                "evaluator_id": "independent-evaluator",
                "evaluator_version": "v1",
                "evidence_digest": evidence_digest,
                "output": {"summary": "verified"},
            }],
        }
        with self.assertRaises(WorkflowConflict):
            self.store.record_plan_result(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, result=result,
                expected_plan_version=running.version,
            )
        completed, receipt = self.store.record_verification(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            task_id="owned-task-final", task_version=9,
            evaluator_id="independent-evaluator", evaluator_version="v1",
            evidence_digest=evidence_digest, accepted=True,
            expected_plan_version=running.version,
        )
        persisted = self.store.record_plan_result(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, result=result,
            expected_plan_version=completed.version,
        )
        replay = self.store.record_plan_result(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, result=result,
            expected_plan_version=completed.version,
        )
        self.assertEqual(persisted.result_digest, replay.result_digest)
        with self.assertRaises(WorkflowConflict):
            self.store.create_plan_revision_proposal(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, expected_plan_version=completed.version,
                additions=[{
                    "subtask_id": "post-finalization",
                    "description": "This must not alter a finalized plan",
                    "required_capabilities": ["research"],
                    "depends_on": ["research"],
                    "requires_approval": True,
                }],
            )
        self.assertEqual(
            self.store.get_plan_result(
                owner=self.owner_a, actor_id="principal-a", plan_id=plan.plan_id
            ).result_digest,
            persisted.result_digest,
        )
        self.assertIsNone(
            self.store.get_plan_result(
                owner=self.owner_b, actor_id="principal-b", plan_id=plan.plan_id
            )
        )
        changed = {
            **result,
            "subtasks": [{
                **result["subtasks"][0],
                "output": {"summary": "replaced"},
            }],
        }
        with self.assertRaises(WorkflowConflict):
            self.store.record_plan_result(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, result=changed,
                expected_plan_version=completed.version,
            )
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE tenant_agent_plan_results SET result_json='{}' WHERE plan_id=?",
                    (plan.plan_id,),
                )

    def test_authorization_fails_closed(self):
        denied = TenantAgentPlanStore(
            Path(self.tmp.name) / "denied.sqlite3",
            authorize=lambda *_: False,
        )
        with self.assertRaises(PermissionError):
            denied.create(
                owner=self.owner_a, actor_id="principal-a",
                idempotency_key="denied", subtasks=self.specs,
            )

    def test_invalid_owner_type_is_rejected(self):
        with self.assertRaises(TypeError):
            self.store.create(
                owner={"tenant_id": "tenant-a"},
                actor_id="planner-service",
                idempotency_key="forged",
                subtasks=self.specs,
            )


    def test_retry_attempt_history_is_authorized_immutable_and_tenant_scoped(self):
        plan = self.create(key="retry-history")
        bound = self.store.set_task(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            task_id="failed-task-original", status="queued",
            expected_version=plan.version,
        )
        running = self.store.update_status(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            status="running", expected_version=bound.version,
        )
        failed = self.store.update_status(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            status="failed", expected_version=running.version,
        )
        retried = self.store.record_retry_attempt(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            previous_task_id="failed-task-original",
            replacement_task_id="replacement-task-2",
            expected_plan_version=failed.version,
        )
        self.assertEqual(retried.subtasks[0].task_id, "replacement-task-2")
        self.assertEqual(retried.subtasks[0].status, "queued")
        self.assertEqual(retried.version, failed.version + 1)

        history = self.store.list_retry_attempts(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].attempt_number, 2)
        self.assertEqual(history[0].previous_task_id, "failed-task-original")
        self.assertEqual(history[0].replacement_task_id, "replacement-task-2")
        self.assertEqual(history[0].authorized_by, "planner-service")

        # Exact retry replay is idempotent; a different replacement cannot
        # overwrite the already-bound attempt.
        replay = self.store.record_retry_attempt(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            previous_task_id="failed-task-original",
            replacement_task_id="replacement-task-2",
            expected_plan_version=failed.version,
        )
        self.assertEqual(replay.version, retried.version)
        with self.assertRaises(WorkflowConflict):
            self.store.record_retry_attempt(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, subtask_id="research",
                previous_task_id="failed-task-original",
                replacement_task_id="replacement-task-3",
                expected_plan_version=retried.version,
            )
        with self.assertRaises(KeyError):
            self.store.list_retry_attempts(
                owner=self.owner_b, actor_id="planner-service",
                plan_id=plan.plan_id, subtask_id="research",
            )
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE tenant_agent_retry_attempts SET authorized_by='attacker' "
                    "WHERE plan_id=? AND subtask_id='research'",
                    (plan.plan_id,),
                )


    def test_retry_budget_is_enforced_inside_store_transaction(self):
        limited = TenantAgentPlanStore(
            Path(self.tmp.name) / "retry-budget.sqlite3",
            authorize=lambda actor, action, resource: actor == "planner-service",
            max_retry_attempts=0,
        )
        plan = limited.create(
            owner=self.owner_a, actor_id="planner-service",
            idempotency_key="retry-budget", subtasks=self.specs,
        )
        bound = limited.set_task(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            task_id="budget-original", status="queued",
            expected_version=plan.version,
        )
        running = limited.update_status(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            status="running", expected_version=bound.version,
        )
        failed = limited.update_status(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
            status="failed", expected_version=running.version,
        )
        self.assertEqual(limited.max_retry_attempts, 0)
        with self.assertRaises(WorkflowConflict):
            limited.record_retry_attempt(
                owner=self.owner_a, actor_id="planner-service",
                plan_id=plan.plan_id, subtask_id="research",
                previous_task_id="budget-original",
                replacement_task_id="budget-replacement",
                expected_plan_version=failed.version,
            )
        self.assertEqual(limited.list_retry_attempts(
            owner=self.owner_a, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
        ), ())
        unchanged = limited.get(
            owner=self.owner_a, actor_id="planner-service", plan_id=plan.plan_id,
        )
        self.assertEqual(unchanged.subtasks[0].task_id, "budget-original")
        self.assertEqual(unchanged.subtasks[0].status, "failed")

    def test_retry_and_subtask_budgets_are_immutable_across_store_instances(self):
        path = Path(self.tmp.name) / "persisted-budgets.sqlite3"
        TenantAgentPlanStore(
            path, authorize=lambda actor, action, resource: True,
            max_subtasks=10, max_retry_attempts=2, max_revision_proposals=5,
        )
        for kwargs in (
            {"max_subtasks": 11, "max_retry_attempts": 2, "max_revision_proposals": 5},
            {"max_subtasks": 10, "max_retry_attempts": 3, "max_revision_proposals": 5},
        ):
            with self.assertRaises(ValueError):
                TenantAgentPlanStore(
                    path, authorize=lambda actor, action, resource: True, **kwargs,
                )

if __name__ == "__main__":
    unittest.main()


    def test_lookup_by_idempotency_key_verifies_original_goal_digest(self):
        goal_digest = hashlib.sha256(b"prepare a launch plan").hexdigest()
        first = self.store.create(
            owner=self.owner_a, actor_id="planner-service",
            idempotency_key="goal-request-1", subtasks=self.specs,
            request_context_digest=goal_digest,
        )
        replay = self.store.get_by_idempotency_key(
            owner=self.owner_a, actor_id="planner-service",
            idempotency_key="goal-request-1",
            request_context_digest=goal_digest,
        )
        self.assertEqual(replay.plan_id, first.plan_id)
        with self.assertRaises(WorkflowConflict):
            self.store.get_by_idempotency_key(
                owner=self.owner_a, actor_id="planner-service",
                idempotency_key="goal-request-1",
                request_context_digest=hashlib.sha256(b"different goal").hexdigest(),
            )
        self.assertIsNone(self.store.get_by_idempotency_key(
            owner=self.owner_a, actor_id="planner-service",
            idempotency_key="not-created",
            request_context_digest=goal_digest,
        ))


    def test_goal_idempotency_lookup_is_stable_for_unsorted_subtask_input(self):
        goal_digest = hashlib.sha256(b"multi-step objective").hexdigest()
        specs = [
            {
                "subtask_id": "z-final",
                "description": "Prepare final output",
                "required_capabilities": ["writing"],
                "depends_on": ["a-research"],
                "requires_approval": True,
            },
            {
                "subtask_id": "a-research",
                "description": "Gather source material",
                "required_capabilities": ["research"],
                "depends_on": [],
                "requires_approval": True,
            },
        ]
        first = self.store.create(
            owner=self.owner_a, actor_id="planner-service",
            idempotency_key="unordered-goal", subtasks=specs,
            request_context_digest=goal_digest,
        )
        replay = self.store.get_by_idempotency_key(
            owner=self.owner_a, actor_id="planner-service",
            idempotency_key="unordered-goal",
            request_context_digest=goal_digest,
        )
        self.assertEqual(replay.plan_id, first.plan_id)
        self.assertEqual(
            [item.subtask_id for item in replay.subtasks],
            ["a-research", "z-final"],
        )
