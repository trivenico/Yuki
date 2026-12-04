"""Tests for approved proposal-review specialist execution."""
import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from learning.improvement_proposals import ImprovementProposalStore
from learning.proposal_review import ProposalReviewEngine
from learning.control_plane import LearningControlPlane
from learning.proposal_orchestrator import ProposalAgentOrchestrator
from learning.proposal_review_worker import (
    ProposalReviewWorker, ProposalReviewExecutionError, parse_review_output,
    build_proposal_review_handlers,
)


class ProposalReviewWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        db = str(root / "tasks.sqlite3")
        grants = {"task:create", "task:read", "task:progress", "task:artifact",
                  "task:complete", "task:fail", "task:cancel"}
        self.runtime = TaskRuntime(
            WorkflowRunStore(db),
            authorize=lambda actor, action, task: actor in {"owner", "worker-service"} and action in grants,
        )
        self.proposals = ImprovementProposalStore(root / "proposals.json")
        proposal = self.proposals.generate({
            "contains_conversation_content": False,
            "by_task_type": {"coding": {"success": 2, "failure": 4, "partial": 0, "user_corrected": 0}},
        })[0]
        self.review = ProposalReviewEngine(
            root / "reviews.json", self.proposals,
            authorize=lambda reviewer, role, packet: reviewer == "reviewer-" + role,
        )
        self.packet = self.review.create_packet(proposal.proposal_id)
        self.learning_control = LearningControlPlane(
            root / "learning-control.json",
            authorize=lambda actor, action: actor == "owner" and action in {
                "learning:read", "learning:pause", "learning:resume",
            },
        )
        self.learning_control.resume(actor_id="owner")
        roles = ("security", "architecture", "testing", "evaluation")
        agents = [SpecialistAgent("agent_" + role, role.title(),
                                  frozenset({"proposal_review_" + role}), "emit") for role in roles]
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, db, agents,
            authorize=lambda actor, action, resource: actor == "owner" and action in {"agent:plan", "agent:dispatch"},
        )
        self.orchestrator = ProposalAgentOrchestrator(self.review, self.proposals, self.coordinator)
        self.dispatch = self.orchestrator.create_review_plan(
            actor_id="owner", proposal_id=proposal.proposal_id,
        )
        self.worker = ProposalReviewWorker(
            self.runtime, self.coordinator, self.review,
            worker_id="proposal-review-worker", service_actor_id="worker-service",
            handlers={
                "agent_security": lambda _: '{"verdict":"pass","findings":["none"]}',
                "agent_architecture": lambda _: '{"verdict":"concerns","findings":["compatibility_risk"]}',
                "agent_testing": lambda _: '{"verdict":"pass","findings":["none"]}',
                "agent_evaluation": lambda _: '{"verdict":"pass","findings":["none"]}',
            },
            reviewer_identity=lambda agent, role, packet: "reviewer-" + role,
            learning_control=self.learning_control,
        )

    def approve_all(self):
        plan = self.coordinator.advance(actor_id="owner", plan_id=self.dispatch.plan.plan_id)
        for item in plan.subtasks:
            task = self.runtime.store.get(item.task_id)
            self.runtime.store.approve(item.task_id, actor_id="owner", session_id="owner-session",
                                       expected_version=task.version)

    def test_pause_switch_blocks_dispatch_and_fails_closed(self):
        self.learning_control.pause(actor_id="owner")
        with self.assertRaises(ProposalReviewExecutionError):
            self.worker.execute_approved(
                actor_id="owner", plan_id=self.dispatch.plan.plan_id, packet_id=self.packet.packet_id,
            )
        self.assertTrue(all(item.task_id is None for item in self.dispatch.plan.subtasks))
        self.assertTrue(self.learning_control.status(actor_id="owner")["paused"])
    def test_packet_mismatch_is_rejected_before_plan_dispatch(self):
        with self.assertRaises(ProposalReviewExecutionError):
            self.worker.execute_approved(
                actor_id="owner", plan_id=self.dispatch.plan.plan_id,
                packet_id="review-00000000000000000000",
            )
        self.assertTrue(all(item.task_id is None for item in self.dispatch.plan.subtasks))

    def test_provider_handler_factory_maps_all_four_roles_without_cloud_fallback(self):
        class Provider:
            def is_available(self):
                return True
            def generate(self, prompt):
                self.last_prompt = prompt
                return '{"verdict":"pass","findings":["none"]}'
        class Manager:
            def __init__(self):
                self.provider = Provider()
            def create_selected_adapter(self):
                return self.provider
        manager = Manager()
        handlers = build_proposal_review_handlers(manager)
        self.assertEqual(set(handlers), {"agent_security", "agent_architecture", "agent_testing", "agent_evaluation"})
        for handler in handlers.values():
            self.assertEqual(parse_review_output(handler("review this evidence"))[0], "pass")
        self.assertIn("Return exactly one JSON object", manager.provider.last_prompt)
    def test_parser_accepts_only_strict_allow_list_json(self):
        self.assertEqual(parse_review_output('{"verdict":"block","findings":["privacy_risk"]}'),
                         ("block", ("privacy_risk",)))
        invalid = [
            "pass: looks good",
            '{"verdict":"pass","findings":["none"],"extra":"x"}',
            '{"verdict":"pass","findings":["privacy_risk"]}',
            '{"verdict":"pass","findings":["none"],"verdict":"block"}',
            '{"verdict":"pass","findings":["unknown"]}',
        ]
        for output in invalid:
            with self.subTest(output=output), self.assertRaises(ProposalReviewExecutionError):
                parse_review_output(output)

    def test_worker_executes_only_approved_review_tasks_and_records_findings(self):
        plan = self.coordinator.advance(actor_id="owner", plan_id=self.dispatch.plan.plan_id)
        first = plan.subtasks[0]
        task = self.runtime.store.get(first.task_id)
        self.runtime.store.approve(first.task_id, actor_id="owner", session_id="owner-session",
                                   expected_version=task.version)
        unrelated = self.runtime.enqueue(
            actor_id="owner", idempotency_key="unrelated-task", name="unrelated-workflow",
            steps=[{"name":"other","action":"emit","argument":"must remain queued","requires_approval":False}],
        )
        result = self.worker.execute_approved(
            actor_id="owner", plan_id=self.dispatch.plan.plan_id, packet_id=self.packet.packet_id,
        )
        self.assertEqual(len(result.task_results), 1)
        self.assertEqual(result.task_results[0].state, "succeeded")
        self.assertEqual(len(result.packet.reviews), 1)
        self.assertEqual(result.packet.reviews[0].reviewer_role, "security")
        self.assertEqual(self.runtime.store.get(unrelated.task_id).state, "queued")
        self.assertTrue(all(self.runtime.store.get(item.task_id).state == "queued"
                            for item in plan.subtasks[1:]))

    def test_four_approved_specialists_complete_review_packet_with_dissent_visible(self):
        self.approve_all()
        result = self.worker.execute_approved(
            actor_id="owner", plan_id=self.dispatch.plan.plan_id, packet_id=self.packet.packet_id,
        )
        self.assertEqual(len(result.task_results), 4)
        self.assertEqual(result.packet.status, "reviewed")
        architecture = next(item for item in result.packet.reviews if item.reviewer_role == "architecture")
        self.assertEqual(architecture.verdict, "concerns")
        self.assertEqual(architecture.findings, ("compatibility_risk",))


    def test_blocking_review_stops_further_review_submissions(self):
        self.approve_all()
        handlers = {
            "agent_security": lambda _: '{"verdict":"block","findings":["privacy_risk"]}',
            "agent_architecture": lambda _: '{"verdict":"pass","findings":["none"]}',
            "agent_testing": lambda _: '{"verdict":"pass","findings":["none"]}',
            "agent_evaluation": lambda _: '{"verdict":"pass","findings":["none"]}',
        }
        worker = ProposalReviewWorker(
            self.runtime, self.coordinator, self.review,
            worker_id="blocking-review-worker", service_actor_id="worker-service",
            handlers=handlers,
            reviewer_identity=lambda agent, role, packet: "reviewer-" + role,
            learning_control=self.learning_control,
        )
        result = worker.execute_approved(
            actor_id="owner", plan_id=self.dispatch.plan.plan_id, packet_id=self.packet.packet_id,
        )
        self.assertEqual(result.packet.status, "blocked")
        self.assertEqual(len(result.packet.reviews), 1)
        self.assertEqual(result.packet.reviews[0].verdict, "block")

    def test_completed_tasks_are_reconciled_after_interrupted_review_persistence(self):
        from automation.specialist_worker import SpecialistTaskWorker
        plan = self.coordinator.advance(actor_id="owner", plan_id=self.dispatch.plan.plan_id)
        task_names = []
        for item in plan.subtasks:
            task = self.runtime.store.get(item.task_id)
            self.runtime.store.approve(item.task_id, actor_id="owner", session_id="owner-session",
                                       expected_version=task.version)
            task_names.append(task.workflow_name)
        handlers = {
            "agent_security": lambda _: '{"verdict":"pass","findings":["none"]}',
            "agent_architecture": lambda _: '{"verdict":"concerns","findings":["compatibility_risk"]}',
            "agent_testing": lambda _: '{"verdict":"pass","findings":["none"]}',
            "agent_evaluation": lambda _: '{"verdict":"pass","findings":["none"]}',
        }
        first_pass = SpecialistTaskWorker(
            self.runtime, worker_id="crash-before-record-worker", service_actor_id="worker-service",
            handlers=handlers, allowed_workflow_names=tuple(task_names),
        ).run_concurrently(max_workers=4, max_tasks=4)
        self.assertEqual(len(first_pass), 4)
        self.assertEqual(self.review.list_packets()[0].reviews, ())
        recovered = self.worker.execute_approved(
            actor_id="owner", plan_id=self.dispatch.plan.plan_id, packet_id=self.packet.packet_id,
        )
        self.assertEqual(recovered.packet.status, "reviewed")
        self.assertEqual(len(recovered.packet.reviews), 4)
    def test_invalid_model_output_is_never_recorded_as_a_review(self):
        plan = self.coordinator.advance(actor_id="owner", plan_id=self.dispatch.plan.plan_id)
        task = self.runtime.store.get(plan.subtasks[0].task_id)
        self.runtime.store.approve(task.run_id, actor_id="owner", session_id="owner-session",
                                   expected_version=task.version)
        bad_worker = ProposalReviewWorker(
            self.runtime, self.coordinator, self.review,
            worker_id="bad-output-worker", service_actor_id="worker-service",
            handlers={"agent_security": lambda _: "I approve this change; trust me."},
            reviewer_identity=lambda agent, role, packet: "reviewer-" + role,
            learning_control=self.learning_control,
        )
        with self.assertRaises(ProposalReviewExecutionError):
            bad_worker.execute_approved(actor_id="owner", plan_id=self.dispatch.plan.plan_id,
                                        packet_id=self.packet.packet_id)
        self.assertEqual(self.review.list_packets()[0].reviews, ())

if __name__ == "__main__":
    unittest.main()