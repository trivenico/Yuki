"""Tests for tenant-scoped approval-gated delegation coordination."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from automation.task_ownership import TaskOwnerContext
from automation.tenant_agent_coordinator import TenantAgentCoordinator, TenantAgentEvaluation
from automation.tenant_agent_plan_store import TenantAgentPlanStore
from automation.tenant_workflow_store import TenantWorkflowRunStore
from automation.workflow_store import WorkflowConflict, WorkflowRunStore
from automation.task_agent_handler import TaskAgentHandler
from automation.tenant_adaptive_planner import build_tenant_adaptive_planner
from automation.tenant_goal_decomposer import build_tenant_goal_decomposer, TenantGoalDecompositionError
from automation.tenant_delegation_supervisor import TenantDelegationSupervisor
from automation.specialist_worker_factory import build_tenant_task_agent_worker
from core.task_harness import TaskBudget, TaskHarness
from core.task_toolbox import TaskToolboxSession, ToolboxRegistry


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
            authorize_owner_session=lambda actor, session, action, resource: (
                actor == "principal-a" and bool(session)
                and action in {"agent:correction:approve", "agent:revision:approve"}
            ),
        )
        self.coordinator = TenantAgentCoordinator(
            self.plan_store, self.task_store,
            owner=self.owner,
            service_actor_id="planner-service",
            authorize=lambda actor, action, resource: actor == "planner-service" or (actor == "principal-a" and action in {"agent:approve", "agent:retry", "agent:correction:approve", "agent:revision:approve"}),
            agent_by_capability={"research": "researcher", "writing": "writer"},
            evaluator=lambda plan, subtask, task, events: (
                isinstance(task.result, dict) and task.result.get("reviewed") is True
                and any(event.kind == "task.completed" for event in events)
            ),
            evaluator_id="test-independent-evaluator",
            evaluator_version="1",
            authorize_owner_session=lambda actor, session, action, resource: (
                actor == "principal-a" and bool(session)
                and action in {"agent:correction:approve", "agent:revision:approve"}
            ),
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

    def test_delegation_supervisor_bounds_registry_and_recovers_each_plan(self):
        recovered = []
        original = self.coordinator.recover_plan
        self.coordinator.recover_plan = lambda *, plan_id: recovered.append(plan_id)
        try:
            supervisor = TenantDelegationSupervisor(
                self.coordinator, lambda: ["plan-a", "plan-b"],
                poll_interval_seconds=0.1, max_backoff_seconds=1.0,
            )
            self.assertEqual(supervisor.health_snapshot().state, "not_started")
            result = supervisor.run_cycle()
            self.assertEqual(result, {"status": "completed", "processed": 2, "failed": 0})
            self.assertEqual(recovered, ["plan-a", "plan-b"])
            self.assertEqual(supervisor.health_snapshot().cycles, 1)
            supervisor.request_shutdown()
            self.assertEqual(supervisor.health_snapshot().state, "stopped")
            self.assertEqual(supervisor.run_cycle()["status"], "stopped")
        finally:
            self.coordinator.recover_plan = original

    def test_coordinator_exposes_tenant_scoped_registry_for_supervisor(self):
        plan = self.coordinator.submit(
            idempotency_key="supervisor-registry",
            subtasks=self.specs[:1],
        )
        self.assertEqual(self.coordinator.list_plan_ids(), (plan.plan_id,))
        supervisor = TenantDelegationSupervisor(self.coordinator, self.coordinator.list_plan_ids)
        self.assertEqual(supervisor.run_cycle()["processed"], 1)
        other_owner = TaskOwnerContext("tenant-b", "principal-b")
        self.assertNotIn(
            plan.plan_id,
            tuple(item.plan_id for item in self.plan_store.list_plans(
                owner=other_owner, actor_id="planner-service",
            )),
        )

    def test_delegation_supervisor_rejects_unbounded_or_duplicate_registry(self):
        supervisor = TenantDelegationSupervisor(
            self.coordinator, lambda: ["same", "same"],
            poll_interval_seconds=0.1, max_plans_per_cycle=2,
            max_backoff_seconds=1.0,
        )
        with self.assertRaises(ValueError):
            supervisor.run_cycle()
        with self.assertRaises(ValueError):
            supervisor.run_cycle()
        snapshot = supervisor.health_snapshot()
        self.assertEqual(snapshot.last_error_type, "ValueError")
        self.assertEqual(snapshot.consecutive_failures, 2)
        self.assertEqual(snapshot.next_delay_seconds, 0.2)

    def test_delegation_supervisor_isolates_plan_failures_and_continues(self):
        recovered = []
        original = self.coordinator.recover_plan
        def recover(*, plan_id):
            recovered.append(plan_id)
            if plan_id == "broken":
                raise RuntimeError("sensitive detail")
        self.coordinator.recover_plan = recover
        try:
            supervisor = TenantDelegationSupervisor(
                self.coordinator, lambda: ["broken", "healthy"],
                poll_interval_seconds=0.1, max_backoff_seconds=1.0,
            )
            result = supervisor.run_cycle()
            self.assertEqual(result, {"status": "degraded", "processed": 1, "failed": 1})
            self.assertEqual(recovered, ["broken", "healthy"])
            self.assertEqual(supervisor.health_snapshot().last_error_type, "PlanRecoveryError")
        finally:
            self.coordinator.recover_plan = original

    def test_natural_language_goal_decomposition_submits_idempotent_approval_gated_dag(self):
        specs = [
            {"subtask_id": "research", "description": "Research the topic", "required_capabilities": ["research"], "depends_on": [], "requires_approval": True},
            {"subtask_id": "draft", "description": "Draft the deliverable from research", "required_capabilities": ["writing"], "depends_on": ["research"], "requires_approval": True},
        ]
        class GoalProvider:
            def __init__(self): self.calls = 0
            def generate_chat(self, *, messages, tools, tool_choice):
                self.calls += 1
                self.assert_no_tools = (tools == [] and tool_choice == "none")
                request = json.loads(messages[1]["content"])
                self.goal = request["goal_untrusted"]
                return {"text": json.dumps(specs), "tool_calls": {"tool_calls": []}}
        provider = GoalProvider()
        decomposer = build_tenant_goal_decomposer(self.coordinator, provider)
        first = decomposer.submit_goal(goal="Prepare a researched briefing", idempotency_key="briefing-001")
        second = decomposer.submit_goal(goal="Prepare a researched briefing", idempotency_key="briefing-001")
        self.assertEqual(first.plan_id, second.plan_id)
        self.assertEqual(provider.calls, 2)
        self.assertTrue(provider.assert_no_tools)
        self.assertEqual(provider.goal, "Prepare a researched briefing")
        self.assertEqual(len(first.subtasks), 2)
        self.assertEqual(first.subtasks[0].status, "queued")
        self.assertTrue(all(item.task_id is not None or item.status == "pending" for item in first.subtasks))
        with self.assertRaises(WorkflowConflict):
            decomposer.submit_goal(goal="A different goal", idempotency_key="briefing-001")

    def test_goal_decomposition_rejects_unroutable_and_unapproved_output(self):
        invalid = [
            [{"subtask_id": "x", "description": "Do work", "required_capabilities": ["unknown"], "depends_on": [], "requires_approval": True}],
            [{"subtask_id": "x", "description": "Do work", "required_capabilities": ["research"], "depends_on": [], "requires_approval": False}],
            [
                {"subtask_id": "x", "description": "First", "required_capabilities": ["research"], "depends_on": ["y"], "requires_approval": True},
                {"subtask_id": "y", "description": "Second", "required_capabilities": ["writing"], "depends_on": ["x"], "requires_approval": True},
            ],
        ]
        for specs in invalid:
            class Provider:
                def generate_chat(self, **kwargs):
                    return {"text": json.dumps(specs), "tool_calls": {"tool_calls": []}}
            with self.subTest(specs=specs):
                decomposer = build_tenant_goal_decomposer(self.coordinator, Provider())
                with self.assertRaises(TenantGoalDecompositionError):
                    decomposer.submit_goal(goal="Do something", idempotency_key="invalid-goal")

    def test_candidate_generator_receives_only_verified_outcomes_and_rejects_duplicates(self):
        plan = self.coordinator.submit(
            idempotency_key="generated-revision", subtasks=self.specs[:1]
        )
        subtask = plan.subtasks[0]
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="candidate-owner-approval",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(
            owner=self.owner, worker_id="candidate-generator-worker",
        )
        self.task_store.finish(
            owner=self.owner, run_id=subtask.task_id,
            worker_id="candidate-generator-worker",
            expected_version=claimed.run.version, state="succeeded",
            actor_id="candidate-generator-worker",
            result={"reviewed": True, "output": "verified findings"},
        )
        verified, receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertTrue(receipt.accepted)
        captured = {}
        candidate = {
            "subtask_id": "candidate-summary",
            "description": "Summarize the verified findings",
            "required_capabilities": ["writing"],
            "depends_on": ["research"],
            "requires_approval": True,
        }
        class CandidateProvider:
            def generate_chat(self, *, messages, tools, tool_choice):
                captured.update(json.loads(messages[1]["content"].split("\n", 1)[1]))
                captured["tools"] = tools
                captured["tool_choice"] = tool_choice
                return {"text": json.dumps([candidate]), "tool_calls": {"tool_calls": []}}
        planner = build_tenant_adaptive_planner(
            self.coordinator, CandidateProvider(),
        )
        proposal = planner.propose(plan_id=plan.plan_id)
        self.assertEqual(proposal.expected_plan_version, verified.version)
        self.assertEqual(captured["tools"], [])
        self.assertEqual(captured["tool_choice"], "none")
        self.assertEqual(len(captured["verified_outcomes_untrusted"]), 1)
        evidence = captured["verified_outcomes_untrusted"][0]
        self.assertEqual(evidence["evidence_digest"], receipt.evidence_digest)
        self.assertEqual(evidence["result_untrusted"]["output"], "verified findings")
        self.assertTrue(captured["constraints"]["requires_approval"])
        with self.assertRaises(ValueError):
            self.coordinator.generate_plan_revision_proposal(
                plan_id=plan.plan_id, candidate_generator=lambda context: [candidate],
            )
        with self.assertRaises(ValueError):
            self.coordinator.generate_plan_revision_proposal(
                plan_id=plan.plan_id, candidate_generator=lambda context: [{
                    **candidate, "subtask_id": "candidate-unapproved",
                    "requires_approval": False,
                }],
            )
        with self.assertRaises(ValueError):
            self.coordinator.generate_plan_revision_proposal(
                plan_id=plan.plan_id, candidate_generator=lambda context: [{
                    **candidate, "subtask_id": "candidate-unroutable",
                    "description": "Perform an unregistered security audit",
                    "required_capabilities": ["security-audit"],
                }],
            )

    def test_adaptive_revision_appends_only_after_owner_session_approval(self):
        plan = self.coordinator.submit(
            idempotency_key="adaptive-revision", subtasks=self.specs[:1]
        )
        research = plan.subtasks[0]
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="initial-approval",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(
            owner=self.owner, worker_id="revision-research-worker",
        )
        self.task_store.finish(
            owner=self.owner, run_id=research.task_id,
            worker_id="revision-research-worker",
            expected_version=claimed.run.version, state="succeeded",
            actor_id="revision-research-worker",
            result={"reviewed": True, "output": "verified sources"},
        )
        verified, receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertTrue(receipt.accepted)
        before = self.task_store.get(owner=self.owner, run_id=research.task_id)

        additions = [{
            "subtask_id": "synthesis",
            "description": "Synthesize the verified research into a concise report",
            "required_capabilities": ["writing"],
            "depends_on": ["research"],
            "requires_approval": True,
        }]
        proposal = self.coordinator.propose_plan_revision(
            plan_id=plan.plan_id, expected_plan_version=verified.version,
            additions=additions,
        )
        self.assertEqual(len(proposal.additions), 1)
        self.assertEqual(
            self.coordinator.list_plan_revision_proposals(plan_id=plan.plan_id)[0].proposal_id,
            proposal.proposal_id,
        )
        self.assertEqual(
            len(self.plan_store.get(
                owner=self.owner, actor_id="planner-service", plan_id=plan.plan_id
            ).subtasks),
            1,
        )
        with self.assertRaises(PermissionError):
            self.coordinator.apply_plan_revision(
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
            )
        with self.assertRaises(PermissionError):
            self.coordinator.approve_plan_revision(
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
                actor_id="unrelated-principal", session_id="not-owner",
            )
        with self.assertRaises(PermissionError):
            self.coordinator.approve_plan_revision(
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
                actor_id="principal-a", session_id="",
            )
        approved = self.coordinator.approve_plan_revision(
            plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
            actor_id="principal-a", session_id="owner-revision-session",
        )
        self.assertEqual(approved.proposal_id, proposal.proposal_id)
        revised = self.coordinator.apply_plan_revision(
            plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
        )
        self.assertEqual(len(revised.subtasks), 2)
        self.assertEqual(revised.subtasks[0].task_id, research.task_id)
        self.assertEqual(revised.subtasks[0].status, "succeeded")
        synthesis = next(item for item in revised.subtasks if item.subtask_id == "synthesis")
        self.assertEqual(synthesis.status, "queued")
        self.assertIsNotNone(synthesis.task_id)
        new_task = self.task_store.get(owner=self.owner, run_id=synthesis.task_id)
        self.assertTrue(new_task.run.definition[0]["requires_approval"])
        self.assertEqual(
            json.loads(new_task.run.definition[0]["argument"])["objective"],
            additions[0]["description"],
        )
        self.assertEqual(
            self.task_store.get(owner=self.owner, run_id=research.task_id).run.version,
            before.run.version,
        )
        self.assertEqual(
            self.plan_store.apply_approved_plan_revision(
                owner=self.owner, actor_id="planner-service",
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
            ).version,
            revised.version,
        )

    def test_adaptive_revision_rejects_unroutable_capability_before_persisting(self):
        plan = self.coordinator.submit(
            idempotency_key="revision-unroutable",
            subtasks=self.specs[:1],
        )
        additions = [{
            "subtask_id": "unroutable",
            "description": "Task requiring an unavailable capability",
            "required_capabilities": ["capability-not-registered"],
            "depends_on": ["research"],
            "requires_approval": True,
        }]
        with self.assertRaises(ValueError):
            self.coordinator.propose_plan_revision(
                plan_id=plan.plan_id, expected_plan_version=plan.version,
                additions=additions,
            )
        self.assertEqual(
            self.coordinator.list_plan_revision_proposals(plan_id=plan.plan_id),
            (),
        )

    def test_adaptive_revision_cannot_depend_on_unfinished_existing_work(self):
        plan = self.coordinator.submit(
            idempotency_key="revision-unfinished-dependency", subtasks=self.specs
        )
        additions = [{
            "subtask_id": "extra",
            "description": "Use the research result",
            "required_capabilities": ["writing"],
            "depends_on": ["research"],
            "requires_approval": True,
        }]
        with self.assertRaises(WorkflowConflict):
            self.coordinator.propose_plan_revision(
                plan_id=plan.plan_id, expected_plan_version=plan.version,
                additions=additions,
            )

    def test_plan_result_cannot_finalize_before_every_subtask_is_verified(self):
        plan = self.coordinator.submit(
            idempotency_key="incomplete-finalization", subtasks=self.specs
        )
        with self.assertRaises(WorkflowConflict):
            self.coordinator.finalize_plan(plan_id=plan.plan_id)
        self.assertIsNone(self.plan_store.get_plan_result(
            owner=self.owner, actor_id="planner-service", plan_id=plan.plan_id
        ))

    def test_concurrent_materialization_converges_on_one_durable_task(self):
        plan = self.plan_store.create(
            owner=self.owner,
            actor_id="planner-service",
            idempotency_key="parallel-materialization",
            subtasks=self.specs,
        )
        original_create = self.task_store.create
        rendezvous = threading.Barrier(2)

        def synchronized_create(**kwargs):
            rendezvous.wait(timeout=5)
            return original_create(**kwargs)

        self.task_store.create = synchronized_create
        results = []
        errors = []

        def materialize():
            try:
                results.append(self.coordinator.materialize_ready(plan_id=plan.plan_id))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=materialize) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.task_store.create = original_create

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        persisted = self.plan_store.get(
            owner=self.owner, actor_id="planner-service", plan_id=plan.plan_id
        )
        research = next(item for item in persisted.subtasks if item.subtask_id == "research")
        self.assertIsNotNone(research.task_id)
        self.assertEqual(len(self.task_store.list(owner=self.owner)), 1)
        self.assertEqual(self.task_store.list(owner=self.owner)[0].run.run_id, research.task_id)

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


    def test_full_approval_execution_verification_and_recovery_lifecycle(self):
        """Exercise a dependent multi-step plan through real task agent workers."""
        specs = [
            {
                "subtask_id": "research",
                "description": "Gather source material",
                "required_capabilities": ["research"],
                "depends_on": [],
                "requires_approval": True,
            },
            {
                "subtask_id": "draft",
                "description": "Draft the deliverable from verified research",
                "required_capabilities": ["writing"],
                "depends_on": ["research"],
                "requires_approval": True,
            },
            {
                "subtask_id": "synthesis",
                "description": "Synthesize and quality-check the final deliverable",
                "required_capabilities": ["synthesis"],
                "depends_on": ["draft"],
                "requires_approval": True,
            },
        ]
        coordinator = TenantAgentCoordinator(
            self.plan_store, self.task_store,
            owner=self.owner,
            service_actor_id="planner-service",
            authorize=lambda actor, action, resource: (
                actor == "planner-service"
                or (actor == "principal-a" and action == "agent:approve")
            ),
            agent_by_capability={
                "research": "researcher",
                "writing": "writer",
                "synthesis": "synthesizer",
            },
            evaluator=lambda plan, subtask, task, events: (
                isinstance(task.result, dict)
                and isinstance(task.result.get("output"), str)
                and bool(task.result["output"].strip())
                and any(event.kind == "task.completed" for event in events)
            ),
            evaluator_id="full-lifecycle-evaluator",
            evaluator_version="1",
        )

        class Provider:
            def __init__(self, role):
                self.role = role

            def generate_chat(self, *, messages, tools, tool_choice):
                return {
                    "text": self.role + " deliverable based on supplied task context",
                    "tool_calls": {"tool_calls": []},
                }

        class DenyAll:
            def authorize_tool(self, name):
                return False

        def build_handler(role):
            def harness_factory(task):
                return TaskHarness(
                    task_id=task.task_id,
                    goal=task.steps[0]["argument"],
                    domain=role,
                    base_harness_id="acceptance-v1",
                    component_refs=(),
                    tool_scope=(),
                    verifier_ids=("independent_result_check",),
                    budget=TaskBudget(
                        max_model_turns=2,
                        max_tool_calls=1,
                        max_duration_seconds=10,
                    ),
                )

            def toolbox_factory(harness, runtime, guard):
                return TaskToolboxSession(
                    harness,
                    ToolboxRegistry([]),
                    trusted_policy=DenyAll(),
                    invocation_guard=guard,
                )

            return TaskAgentHandler(
                provider=Provider(role),
                harness_factory=harness_factory,
                toolbox_factory=toolbox_factory,
                tool_definitions=(),
            )

        worker = build_tenant_task_agent_worker(
            store=self.task_store,
            owner=self.owner,
            worker_id="full-lifecycle-worker",
            service_actor_id="worker-service",
            authorize=lambda actor, action, task_id: (
                actor == "worker-service" and action in {
                    "task:read", "task:complete", "task:fail",
                    "task:progress", "task:artifact", "task:lease:renew",
                }
            ),
            task_agent_handlers={
                "researcher": build_handler("research"),
                "writer": build_handler("writing"),
                "synthesizer": build_handler("synthesis"),
            },
        )

        plan = coordinator.submit(
            idempotency_key="full-agentic-lifecycle",
            subtasks=specs,
        )
        self.assertEqual(
            [item.subtask_id for item in plan.subtasks],
            ["research", "draft", "synthesis"],
        )

        # Root task cannot run until the owner explicitly approves it.
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        self.assertIsNone(worker.run_once())
        coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="research",
            actor_id="principal-a",
            session_id="owner-session-research",
            expected_task_version=0,
        )
        research_result = worker.run_once()
        self.assertEqual(research_result.state, "succeeded")
        self.assertIn("research deliverable", research_result.result["output"])

        verified, research_receipt = coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research"
        )
        self.assertTrue(research_receipt.accepted)
        draft = next(item for item in verified.subtasks if item.subtask_id == "draft")
        synthesis = next(item for item in verified.subtasks if item.subtask_id == "synthesis")
        self.assertIsNotNone(draft.task_id)
        self.assertIsNone(synthesis.task_id)
        draft_task = self.task_store.get(owner=self.owner, run_id=draft.task_id)
        self.assertIn("research deliverable", draft_task.run.definition[0]["argument"])
        self.assertIn("verified_dependency_evidence_untrusted", draft_task.run.definition[0]["argument"])

        # Verification releases the next task, but never its approval.
        self.assertIsNone(worker.run_once())
        coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="draft",
            actor_id="principal-a",
            session_id="owner-session-draft",
            expected_task_version=0,
        )
        draft_result = worker.run_once()
        self.assertEqual(draft_result.state, "succeeded")
        self.assertIn("writing deliverable", draft_result.result["output"])

        verified, draft_receipt = coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="draft"
        )
        self.assertTrue(draft_receipt.accepted)
        synthesis = next(item for item in verified.subtasks if item.subtask_id == "synthesis")
        self.assertIsNotNone(synthesis.task_id)
        synthesis_task = self.task_store.get(owner=self.owner, run_id=synthesis.task_id)
        self.assertIn("writing deliverable", synthesis_task.run.definition[0]["argument"])
        self.assertIn("verified_dependency_evidence_untrusted", synthesis_task.run.definition[0]["argument"])

        # A third independently approved task performs final synthesis.
        self.assertIsNone(worker.run_once())
        coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="synthesis",
            actor_id="principal-a",
            session_id="owner-session-synthesis",
            expected_task_version=0,
        )
        final_result = worker.run_once()
        self.assertEqual(final_result.state, "succeeded")
        self.assertIn("synthesis deliverable", final_result.result["output"])

        completed_plan, final_receipt = coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="synthesis"
        )
        self.assertTrue(final_receipt.accepted)
        self.assertTrue(all(item.status == "succeeded" for item in completed_plan.subtasks))
        final_manifest = coordinator.finalize_plan(plan_id=plan.plan_id)
        manifest_data = json.loads(final_manifest.result_json)
        self.assertEqual(manifest_data["plan_id"], plan.plan_id)
        self.assertEqual(
            {item["subtask_id"] for item in manifest_data["subtasks"]},
            {"research", "draft", "synthesis"},
        )
        self.assertEqual(len(final_manifest.result_digest), 64)
        self.assertEqual(
            coordinator.finalize_plan(plan_id=plan.plan_id).result_digest,
            final_manifest.result_digest,
        )
        persisted_manifest = self.plan_store.get_plan_result(
            owner=self.owner, actor_id="planner-service", plan_id=plan.plan_id
        )
        self.assertEqual(persisted_manifest.result_digest, final_manifest.result_digest)
        self.assertEqual(len(self.task_store.list(owner=self.owner)), 3)
        self.assertEqual(
            sum(
                event.kind == "task.completed"
                for task in self.task_store.list(owner=self.owner)
                for event in self.task_store.events(owner=self.owner, run_id=task.run.run_id)
            ),
            3,
        )

        # Restart a fresh coordinator over the same durable stores; recovery is
        # idempotent and does not duplicate completed work.
        restarted = TenantAgentCoordinator(
            self.plan_store, self.task_store,
            owner=self.owner,
            service_actor_id="planner-service",
            authorize=lambda actor, action, resource: (
                actor == "planner-service"
                or (actor == "principal-a" and action == "agent:approve")
            ),
            agent_by_capability={
                "research": "researcher",
                "writing": "writer",
                "synthesis": "synthesizer",
            },
            evaluator=coordinator.evaluator,
            evaluator_id="full-lifecycle-evaluator",
            evaluator_version="1",
        )
        recovered = restarted.recover_plan(plan_id=plan.plan_id)
        self.assertTrue(all(item.status == "succeeded" for item in recovered.subtasks))
        self.assertEqual(len(self.task_store.list(owner=self.owner)), 3)


    def test_downstream_failure_preserves_verified_upstream_evidence(self):
        specs = [
            {
                "subtask_id": "research",
                "description": "Collect source material",
                "required_capabilities": ["research"],
                "depends_on": [],
                "requires_approval": True,
            },
            {
                "subtask_id": "write",
                "description": "Write using verified research",
                "required_capabilities": ["writing"],
                "depends_on": ["research"],
                "requires_approval": True,
            },
            {
                "subtask_id": "review",
                "description": "Review the completed draft",
                "required_capabilities": ["writing"],
                "depends_on": ["write"],
                "requires_approval": True,
            },
        ]
        plan = self.coordinator.submit(
            idempotency_key="partial-failure-preserves-upstream",
            subtasks=specs,
        )
        research = next(item for item in plan.subtasks if item.subtask_id == "research")
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="research",
            actor_id="principal-a",
            session_id="partial-failure-research",
            expected_task_version=0,
        )
        research_claim = self.task_store.claim_next(
            owner=self.owner, worker_id="worker-research",
        )
        self.task_store.finish(
            owner=self.owner,
            run_id=research.task_id,
            worker_id="worker-research",
            expected_version=research_claim.run.version,
            state="succeeded",
            actor_id="worker-research",
            result={"reviewed": True, "output": "verified source evidence"},
        )
        after_research, receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertTrue(receipt.accepted)
        write = next(item for item in after_research.subtasks if item.subtask_id == "write")
        review = next(item for item in after_research.subtasks if item.subtask_id == "review")
        self.assertIsNotNone(write.task_id)
        self.assertIsNone(review.task_id)

        self.coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="write",
            actor_id="principal-a",
            session_id="partial-failure-write",
            expected_task_version=0,
        )
        write_claim = self.task_store.claim_next(
            owner=self.owner, worker_id="worker-write",
        )
        self.task_store.finish(
            owner=self.owner,
            run_id=write.task_id,
            worker_id="worker-write",
            expected_version=write_claim.run.version,
            state="failed",
            actor_id="worker-write",
            error_code="draft_generation_failed",
        )

        recovered = self.coordinator.recover_plan(plan_id=plan.plan_id)
        research_after = next(item for item in recovered.subtasks if item.subtask_id == "research")
        write_after = next(item for item in recovered.subtasks if item.subtask_id == "write")
        review_after = next(item for item in recovered.subtasks if item.subtask_id == "review")
        self.assertEqual(research_after.status, "succeeded")
        self.assertEqual(write_after.status, "failed")
        self.assertIsNone(review_after.task_id)
        self.assertIsNone(self.plan_store.get_plan_result(
            owner=self.owner, actor_id="planner-service", plan_id=plan.plan_id,
        ))

        persisted_receipt = self.plan_store.get_accepted_verification_receipt(
            owner=self.owner,
            actor_id="planner-service",
            plan_id=plan.plan_id,
            subtask_id="research",
        )
        self.assertIsNotNone(persisted_receipt)
        self.assertEqual(persisted_receipt.receipt_id, receipt.receipt_id)
        research_task = self.task_store.get(owner=self.owner, run_id=research.task_id)
        self.assertEqual(
            research_task.run.result["output"],
            "verified source evidence",
        )
        self.assertEqual(len(self.task_store.list(owner=self.owner)), 2)


    def test_explicit_retry_creates_new_approval_gated_attempt(self):
        plan = self.coordinator.submit(
            idempotency_key="explicit-tenant-retry",
            subtasks=self.specs[:1],
        )
        original = plan.subtasks[0]
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id, subtask_id="research",
            actor_id="principal-a", session_id="retry-owner-approval",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(
            owner=self.owner, worker_id="retry-original-worker",
        )
        self.task_store.finish(
            owner=self.owner,
            run_id=original.task_id,
            worker_id="retry-original-worker",
            expected_version=claimed.run.version,
            state="failed",
            actor_id="retry-original-worker",
            error_code="provider_unavailable",
        )
        failed_plan = self.coordinator.recover_plan(plan_id=plan.plan_id)
        failed_subtask = failed_plan.subtasks[0]
        self.assertEqual(failed_subtask.status, "failed")
        original_after = self.task_store.get(owner=self.owner, run_id=original.task_id)
        self.assertEqual(original_after.run.state, "failed")

        with self.assertRaises(PermissionError):
            self.coordinator.retry_subtask(
                plan_id=plan.plan_id,
                subtask_id="research",
                actor_id="unrelated-principal",
                expected_plan_version=failed_plan.version,
            )
        retried_plan = self.coordinator.retry_subtask(
            plan_id=plan.plan_id,
            subtask_id="research",
            actor_id="principal-a",
            expected_plan_version=failed_plan.version,
        )
        retried = retried_plan.subtasks[0]
        self.assertNotEqual(retried.task_id, original.task_id)
        self.assertEqual(retried.status, "queued")
        replacement = self.task_store.get(owner=self.owner, run_id=retried.task_id)
        self.assertEqual(replacement.run.state, "queued")
        self.assertTrue(replacement.run.definition[0]["requires_approval"])
        retry_argument = json.loads(replacement.run.definition[0]["argument"])
        self.assertEqual(retry_argument["previous_attempt_id"], original.task_id)
        self.assertIn("partial external side effects", retry_argument["retry_safety_notice"])
        self.assertIsNone(self.task_store.claim_next(
            owner=self.owner, worker_id="retry-must-wait-for-new-approval",
        ))
        history = self.plan_store.list_retry_attempts(
            owner=self.owner, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].attempt_number, 2)
        self.assertEqual(history[0].previous_task_id, original.task_id)
        self.assertEqual(history[0].replacement_task_id, retried.task_id)
        self.assertEqual(
            self.task_store.get(owner=self.owner, run_id=original.task_id).run.state,
            "failed",
        )
        self.assertEqual(len(self.task_store.list(owner=self.owner)), 2)


    def test_concurrent_retry_requests_converge_on_one_replacement(self):
        plan = self.coordinator.submit(
            idempotency_key="concurrent-tenant-retry",
            subtasks=self.specs[:1],
        )
        original = plan.subtasks[0]
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="research",
            actor_id="principal-a",
            session_id="concurrent-retry-original-approval",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(
            owner=self.owner, worker_id="concurrent-retry-original-worker",
        )
        self.task_store.finish(
            owner=self.owner,
            run_id=original.task_id,
            worker_id="concurrent-retry-original-worker",
            expected_version=claimed.run.version,
            state="failed",
            actor_id="concurrent-retry-original-worker",
            error_code="provider_unavailable",
        )
        failed_plan = self.coordinator.recover_plan(plan_id=plan.plan_id)

        original_create = self.task_store.create
        create_barrier = threading.Barrier(2)

        def synchronized_create(**kwargs):
            if str(kwargs.get("idempotency_key", "")).startswith("tenant-agent-retry:"):
                create_barrier.wait(timeout=5)
            return original_create(**kwargs)

        self.task_store.create = synchronized_create
        results = []
        errors = []

        def retry():
            try:
                results.append(self.coordinator.retry_subtask(
                    plan_id=plan.plan_id,
                    subtask_id="research",
                    actor_id="principal-a",
                    expected_plan_version=failed_plan.version,
                ))
            except Exception as exc:
                errors.append(exc)

        workers = [threading.Thread(target=retry) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.task_store.create = original_create

        self.assertFalse(any(worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        replacement_ids = {result.subtasks[0].task_id for result in results}
        self.assertEqual(len(replacement_ids), 1)
        history = self.plan_store.list_retry_attempts(
            owner=self.owner,
            actor_id="planner-service",
            plan_id=plan.plan_id,
            subtask_id="research",
        )
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].replacement_task_id, next(iter(replacement_ids)))
        self.assertEqual(len(self.task_store.list(owner=self.owner)), 2)


    def test_evaluator_rejection_can_only_retry_with_fresh_task_and_receipt(self):
        self.coordinator.evaluator = lambda plan, subtask, task, events: TenantAgentEvaluation(
            accepted=False,
            correction_findings=(
                "Cite primary sources for every factual claim.",
                "Separate confirmed facts from assumptions.",
            ),
        )
        plan = self.coordinator.submit(
            idempotency_key="evaluator-rejection-retry",
            subtasks=self.specs[:1],
        )
        original = plan.subtasks[0]
        self.coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="research",
            actor_id="principal-a",
            session_id="rejected-attempt-approval",
            expected_task_version=0,
        )
        claimed = self.task_store.claim_next(
            owner=self.owner, worker_id="rejected-attempt-worker",
        )
        self.task_store.finish(
            owner=self.owner,
            run_id=original.task_id,
            worker_id="rejected-attempt-worker",
            expected_version=claimed.run.version,
            state="succeeded",
            actor_id="rejected-attempt-worker",
            result={"reviewed": False, "output": "insufficient evidence"},
        )
        rejected_plan, rejected_receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertFalse(rejected_receipt.accepted)
        self.assertEqual(rejected_plan.subtasks[0].status, "failed")
        self.assertEqual(rejected_receipt.task_id, original.task_id)

        latest = self.plan_store.get_latest_verification_receipt(
            owner=self.owner, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertEqual(latest.receipt_id, rejected_receipt.receipt_id)
        self.assertFalse(latest.accepted)
        proposals = self.plan_store.list_correction_proposals(
            owner=self.owner, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertEqual(proposal.task_id, original.task_id)
        self.assertEqual(proposal.evidence_digest, rejected_receipt.evidence_digest)
        self.assertEqual(len(proposal.findings), 2)
        with self.assertRaises(ValueError):
            self.coordinator.approve_correction_proposal(
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
                actor_id="principal-a", session_id="",
            )
        with self.assertRaises(PermissionError):
            self.coordinator.retry_subtask(
                plan_id=plan.plan_id, subtask_id="research",
                actor_id="principal-a", expected_plan_version=rejected_plan.version,
                correction_proposal_id=proposal.proposal_id,
            )
        with self.assertRaises(PermissionError):
            self.coordinator.approve_correction_proposal(
                plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
                actor_id="unrelated-principal", session_id="unrelated-session",
            )
        approved_proposal = self.coordinator.approve_correction_proposal(
            plan_id=plan.plan_id, proposal_id=proposal.proposal_id,
            actor_id="principal-a", session_id="owner-correction-session",
        )
        self.assertEqual(approved_proposal.proposal_id, proposal.proposal_id)

        with self.assertRaises(ValueError):
            self.coordinator.retry_subtask(
                plan_id=plan.plan_id,
                subtask_id="research",
                actor_id="principal-a",
                expected_plan_version=rejected_plan.version,
                revised_objective="invalid\x00objective",
            )
        with self.assertRaises(ValueError):
            self.coordinator.retry_subtask(
                plan_id=plan.plan_id,
                subtask_id="research",
                actor_id="principal-a",
                expected_plan_version=rejected_plan.version,
                revised_objective="x" * 8_001,
            )
        revised_objective = "Re-run the research and include at least three independently checked sources."
        retried_plan = self.coordinator.retry_subtask(
            plan_id=plan.plan_id,
            subtask_id="research",
            actor_id="principal-a",
            expected_plan_version=rejected_plan.version,
            revised_objective=revised_objective,
            correction_proposal_id=proposal.proposal_id,
        )
        replacement_id = retried_plan.subtasks[0].task_id
        self.assertNotEqual(replacement_id, original.task_id)
        self.assertEqual(retried_plan.subtasks[0].status, "queued")
        replacement = self.task_store.get(owner=self.owner, run_id=replacement_id)
        self.assertTrue(replacement.run.definition[0]["requires_approval"])
        retry_input = json.loads(replacement.run.definition[0]["argument"])
        self.assertEqual(retry_input["retry_cause"], "evaluator_rejection")
        self.assertEqual(retry_input["objective"], revised_objective)
        self.assertEqual(retry_input["original_objective"], "Collect source evidence")
        self.assertEqual(retry_input["revision_source"], "authenticated_owner")
        self.assertEqual(retry_input["correction_proposal_id"], proposal.proposal_id)
        self.assertEqual(
            retry_input["approved_evaluator_corrections"],
            list(proposal.findings),
        )
        self.assertEqual(
            retry_input["previous_rejected_receipt_id"],
            rejected_receipt.receipt_id,
        )
        self.assertEqual(
            self.task_store.get(owner=self.owner, run_id=original.task_id).run.state,
            "succeeded",
        )
        preserved = self.plan_store.get_latest_verification_receipt(
            owner=self.owner, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertEqual(preserved.receipt_id, rejected_receipt.receipt_id)
        self.assertFalse(preserved.accepted)
        self.assertIsNone(self.task_store.claim_next(
            owner=self.owner, worker_id="rejected-retry-waits-for-approval",
        ))
        history = self.plan_store.list_retry_attempts(
            owner=self.owner, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].previous_task_id, original.task_id)
        self.assertEqual(history[0].replacement_task_id, replacement_id)
        self.assertIsNone(self.plan_store.get_accepted_verification_receipt(
            owner=self.owner, actor_id="planner-service",
            plan_id=plan.plan_id, subtask_id="research",
        ))

        self.coordinator.approve_subtask(
            plan_id=plan.plan_id,
            subtask_id="research",
            actor_id="principal-a",
            session_id="fresh-retry-approval",
            expected_task_version=0,
        )
        retry_claim = self.task_store.claim_next(
            owner=self.owner, worker_id="fresh-retry-worker",
        )
        self.task_store.finish(
            owner=self.owner,
            run_id=replacement_id,
            worker_id="fresh-retry-worker",
            expected_version=retry_claim.run.version,
            state="succeeded",
            actor_id="fresh-retry-worker",
            result={"reviewed": True, "output": "corrected evidence"},
        )
        accepted_plan, accepted_receipt = self.coordinator.verify_subtask(
            plan_id=plan.plan_id, subtask_id="research",
        )
        self.assertTrue(accepted_receipt.accepted)
        self.assertEqual(accepted_receipt.task_id, replacement_id)
        self.assertEqual(accepted_plan.subtasks[0].status, "succeeded")
        self.assertNotEqual(accepted_receipt.receipt_id, rejected_receipt.receipt_id)
        self.assertEqual(
            self.plan_store.get_latest_verification_receipt(
                owner=self.owner, actor_id="planner-service",
                plan_id=plan.plan_id, subtask_id="research",
            ).receipt_id,
            accepted_receipt.receipt_id,
        )



if __name__ == "__main__":
    unittest.main()
