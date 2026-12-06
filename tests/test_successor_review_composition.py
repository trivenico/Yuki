"""Tests for mandatory trusted-adapter successor-review composition."""
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from automation.independent_review_successors import ReviewSuccessorProposalStore
from automation.mission_store import MissionStore
from automation.review_evidence_store import ReviewEvidenceStore
from automation.successor_review_composition import SuccessorReviewComposition
from automation.successor_review_decisions import SuccessorReviewDecisionStore
from automation.successor_review_materializer import SuccessorReviewMaterializer
from automation.successor_review_pipeline import SuccessorReviewPipeline
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class SuccessorReviewCompositionTests(unittest.TestCase):
    def test_composition_wires_all_concrete_stores_and_verifier(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = TaskRuntime(
                WorkflowRunStore(str(root / "workflow.sqlite3")),
                authorize=lambda actor, action, resource: actor == "service",
            )
            allow = lambda *args: True
            empty_scope = lambda *args: {}
            audit = lambda event: None
            composition = SuccessorReviewComposition(
                runtime=runtime,
                proposal_database_path=str(root / "proposals.sqlite3"),
                materializer_database_path=str(root / "materializer.sqlite3"),
                decision_database_path=str(root / "decisions.sqlite3"),
                evidence_database_path=str(root / "evidence.sqlite3"),
                proposal_authorize=allow,
                predecessor_scope=empty_scope,
                reviewer_eligible=allow,
                proposal_manifest_resolver=lambda *args: (),
                proposal_audit=audit,
                materializer_authorize=allow,
                materializer_live_scope=empty_scope,
                reviewer_info=empty_scope,
                materializer_manifest_resolver=lambda *args: (),
                evidence_available=allow,
                decision_authorize=allow,
                decision_review_scope=empty_scope,
                reviewer_task_state=lambda *args: "succeeded",
                decision_audit=audit,
                evidence_authorize=allow,
                evidence_task_state=lambda *args: "succeeded",
                review_allows_evidence=allow,
                evidence_audit=audit,
                verification_live_scope=empty_scope,
                mission_authorize=allow,
            )
            self.assertIsInstance(composition.proposals, ReviewSuccessorProposalStore)
            self.assertIsInstance(composition.missions, MissionStore)
            self.assertEqual(composition.missions.database_path, runtime.store.database_path)
            self.assertIsInstance(composition.evidence, ReviewEvidenceStore)
            self.assertIsInstance(composition.materializer, SuccessorReviewMaterializer)
            self.assertIsInstance(composition.decisions, SuccessorReviewDecisionStore)
            self.assertIsInstance(composition.pipeline, SuccessorReviewPipeline)
            self.assertTrue(callable(composition.evidence_verifier))

    def test_verified_decision_commits_canonical_mission_and_replay_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflow = WorkflowRunStore(str(root / "workflow.sqlite3"))
            runtime = TaskRuntime(workflow, authorize=lambda *args: True)
            allow = lambda *args: True
            empty = lambda *args: {}
            audit = lambda event: None
            composition = SuccessorReviewComposition(
                runtime=runtime,
                proposal_database_path=str(root / "proposals.sqlite3"),
                materializer_database_path=str(root / "materializer.sqlite3"),
                decision_database_path=str(root / "decisions.sqlite3"),
                evidence_database_path=str(root / "evidence.sqlite3"),
                proposal_authorize=allow, predecessor_scope=empty,
                reviewer_eligible=allow, proposal_manifest_resolver=lambda *args: (),
                proposal_audit=audit, materializer_authorize=allow,
                materializer_live_scope=empty, reviewer_info=empty,
                materializer_manifest_resolver=lambda *args: (),
                evidence_available=allow, decision_authorize=allow,
                decision_review_scope=empty, reviewer_task_state=lambda *args: "succeeded",
                decision_audit=audit, evidence_authorize=allow,
                evidence_task_state=lambda *args: "succeeded",
                review_allows_evidence=allow, evidence_audit=audit,
                verification_live_scope=empty, mission_authorize=allow,
            )
            plan = {"subtasks": [{
                "subtask_id": "build", "executor_agent_id": "coder",
                "dependencies": [], "acceptance_criteria": ["build succeeds"],
            }]}
            composition.missions.create(
                mission_id="mission-1", plan_id="plan-1", owner_id="alice",
                plan=plan, initial_decision_digest="a" * 64,
            )
            task = workflow.create(
                idempotency_key="build-task", workflow_name="coding",
                definition=[{"name": "execute", "action": "emit", "argument": "ok",
                             "requires_approval": True}],
                owner_id="alice",
            )
            composition.missions.link_task(
                mission_id="mission-1", owner_id="alice",
                subtask_id="build", task_id=task.run_id,
            )
            approved = workflow.approve(
                task.run_id, actor_id="alice", session_id="build-session",
                expected_version=task.version,
            )
            claimed = workflow.claim_next(worker_id="alice", lease_seconds=60)
            self.assertEqual(claimed.run_id, approved.run_id)
            workflow.transition_with_event(
                claimed.run_id, expected_version=claimed.version, to_state="succeeded",
                event_kind="task.completed", actor_id="alice",
                event_payload={"result": "ok"}, result={"status": "ok"},
                expected_lease_owner="alice",
            )
            composition.missions.mark_source_task_succeeded(
                owner_id="alice", mission_id="mission-1",
                subtask_id="build", task_id=task.run_id,
            )
            proposal = SimpleNamespace(
                owner_id="alice", successor_review_id="review-1",
                mission_id="mission-1", plan_id="plan-1", subtask_id="build",
                manifest_digest="b" * 64, mission_version=3,
                supersedes_decision_digest="a" * 64,
            )
            decision = SimpleNamespace(
                owner_id="alice", review_id="review-1", mission_id="mission-1",
                manifest_digest="b" * 64, plan_id="plan-1", subtask_id="build",
                supersedes_decision_digest="a" * 64, outcome="verified",
                decision_digest="c" * 64,
            )
            first = composition._reconcile_verified(
                owner_id="alice", proposal=proposal, decision=decision,
            )
            replay = composition._reconcile_verified(
                owner_id="alice", proposal=proposal, decision=decision,
            )
            self.assertTrue(first.applied)
            self.assertFalse(replay.applied)
            self.assertEqual(first.new_version, 4)
            self.assertEqual(replay.new_version, 4)
            current = composition.missions.get(
                mission_id="mission-1", owner_id="alice",
            )
            self.assertEqual(current.version, 4)
            self.assertEqual(current.active_decision_digest, "c" * 64)

            mismatched = SimpleNamespace(**{
                **decision.__dict__, "manifest_digest": "d" * 64,
            })
            with self.assertRaises(PermissionError):
                composition._reconcile_verified(
                    owner_id="alice", proposal=proposal, decision=mismatched,
                )
            unchanged = composition.missions.get(
                mission_id="mission-1", owner_id="alice",
            )
            self.assertEqual(unchanged.version, 4)
            self.assertEqual(unchanged.active_decision_digest, "c" * 64)

    def test_public_pipeline_reconciles_only_after_scope_and_evidence_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflow = WorkflowRunStore(str(root / "workflow.sqlite3"))
            runtime = TaskRuntime(workflow, authorize=lambda *args: True)
            allow = lambda *args: True
            empty = lambda *args: {}
            audit = lambda event: None
            composition = SuccessorReviewComposition(
                runtime=runtime,
                proposal_database_path=str(root / "proposals.sqlite3"),
                materializer_database_path=str(root / "materializer.sqlite3"),
                decision_database_path=str(root / "decisions.sqlite3"),
                evidence_database_path=str(root / "evidence.sqlite3"),
                proposal_authorize=allow, predecessor_scope=empty,
                reviewer_eligible=allow, proposal_manifest_resolver=lambda *args: (),
                proposal_audit=audit, materializer_authorize=allow,
                materializer_live_scope=empty, reviewer_info=empty,
                materializer_manifest_resolver=lambda *args: (),
                evidence_available=allow, decision_authorize=allow,
                decision_review_scope=empty, reviewer_task_state=lambda *args: "succeeded",
                decision_audit=audit, evidence_authorize=allow,
                evidence_task_state=lambda *args: "succeeded",
                review_allows_evidence=allow, evidence_audit=audit,
                verification_live_scope=empty, mission_authorize=allow,
            )
            composition.missions.create(
                mission_id="mission-2", plan_id="plan-2", owner_id="alice",
                plan={"subtasks": [{
                    "subtask_id": "build", "executor_agent_id": "coder",
                    "dependencies": [], "acceptance_criteria": ["build succeeds"],
                }]},
                initial_decision_digest="a" * 64,
            )
            task = workflow.create(
                idempotency_key="pipeline-build-task", workflow_name="coding",
                definition=[{"name": "execute", "action": "emit", "argument": "ok",
                             "requires_approval": True}],
                owner_id="alice",
            )
            composition.missions.link_task(
                mission_id="mission-2", owner_id="alice",
                subtask_id="build", task_id=task.run_id,
            )
            approved = workflow.approve(
                task.run_id, actor_id="alice", session_id="pipeline-build",
                expected_version=task.version,
            )
            claimed = workflow.claim_next(worker_id="alice", lease_seconds=60)
            workflow.transition_with_event(
                claimed.run_id, expected_version=claimed.version, to_state="succeeded",
                event_kind="task.completed", actor_id="alice",
                event_payload={"result": "ok"}, result={"status": "ok"},
                expected_lease_owner="alice",
            )
            composition.missions.mark_source_task_succeeded(
                owner_id="alice", mission_id="mission-2",
                subtask_id="build", task_id=task.run_id,
            )
            proposal = SimpleNamespace(
                owner_id="alice", successor_review_id="review-2",
                status="approved_pending_task", reviewer_agent_id="reviewer",
                mission_id="mission-2", plan_id="plan-2", subtask_id="build",
                executor_agent_id="coder", supersedes_review_id="prior-review",
                supersedes_decision_digest="a" * 64, manifest_digest="b" * 64,
                mission_version=3,
            )
            decision = SimpleNamespace(
                owner_id="alice", review_id="review-2",
                reviewer_agent_id="reviewer", reviewer_task_id="review-task-2",
                mission_id="mission-2", plan_id="plan-2", subtask_id="build",
                executor_agent_id="coder", supersedes_review_id="prior-review",
                supersedes_decision_digest="a" * 64, manifest_digest="b" * 64,
                outcome="verified", decision_digest="c" * 64,
            )
            class ProposalReader:
                def get(self, **kwargs):
                    self.assertion = kwargs
                    return proposal
            class DecisionReader:
                def get(self, **kwargs):
                    return decision
            class ReviewerTaskReader:
                def get_task_id_for_review(self, **kwargs):
                    return "review-task-2"
            composition.pipeline.proposals = ProposalReader()
            composition.pipeline.decisions = DecisionReader()
            composition.pipeline.materializer = ReviewerTaskReader()
            verified = []
            composition.pipeline.verify_evidence = lambda *args: verified.append(args) or False

            # A verifier outage, exception, or non-True result must fail closed
            # before the canonical mission aggregate can be advanced.
            from automation.successor_review_pipeline import SuccessorReviewPipelineError
            with self.assertRaises(SuccessorReviewPipelineError):
                composition.pipeline.verify_and_reconcile(
                    owner_id="alice", review_id="review-2",
                )
            rejected = composition.missions.get(
                mission_id="mission-2", owner_id="alice",
            )
            self.assertEqual(rejected.version, 3)
            self.assertEqual(rejected.active_decision_digest, "a" * 64)
            self.assertEqual(len(verified), 1)

            composition.pipeline.verify_evidence = lambda *args: verified.append(args) or True
            result = composition.pipeline.verify_and_reconcile(
                owner_id="alice", review_id="review-2",
            )
            self.assertTrue(result["reconciled"])
            self.assertEqual(len(verified), 2)
            self.assertEqual(result["reconciliation"].new_version, 4)
            replay = composition.pipeline.verify_and_reconcile(
                owner_id="alice", review_id="review-2",
            )
            self.assertTrue(replay["reconciled"])
            self.assertFalse(replay["reconciliation"].applied)
            self.assertEqual(
                composition.missions.get(mission_id="mission-2", owner_id="alice").version,
                4,
            )

    def test_missing_authority_callback_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = TaskRuntime(
                WorkflowRunStore(str(root / "workflow.sqlite3")),
                authorize=lambda *args: True,
            )
            with self.assertRaisesRegex(TypeError, "trusted composition callbacks"):
                SuccessorReviewComposition(
                    runtime=runtime,
                    proposal_database_path=str(root / "p.sqlite3"),
                    materializer_database_path=str(root / "m.sqlite3"),
                    decision_database_path=str(root / "d.sqlite3"),
                    evidence_database_path=str(root / "e.sqlite3"),
                    proposal_authorize=None,
                    predecessor_scope=lambda *args: {},
                    reviewer_eligible=lambda *args: True,
                    proposal_manifest_resolver=lambda *args: (),
                    proposal_audit=lambda event: None,
                    materializer_authorize=lambda *args: True,
                    materializer_live_scope=lambda *args: {},
                    reviewer_info=lambda *args: {},
                    materializer_manifest_resolver=lambda *args: (),
                    evidence_available=lambda *args: True,
                    decision_authorize=lambda *args: True,
                    decision_review_scope=lambda *args: {},
                    reviewer_task_state=lambda *args: "succeeded",
                    decision_audit=lambda event: None,
                    evidence_authorize=lambda *args: True,
                    evidence_task_state=lambda *args: "succeeded",
                    review_allows_evidence=lambda *args: True,
                    evidence_audit=lambda event: None,
                    verification_live_scope=lambda *args: {},
                    mission_authorize=lambda *args: True,
                )


    def test_composition_rejects_database_path_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflow_path = str(root / "workflow.sqlite3")
            runtime = TaskRuntime(
                WorkflowRunStore(workflow_path),
                authorize=lambda actor, action, resource: actor == "service",
            )
            allow = lambda *args: True
            scope = lambda *args: {}
            audit = lambda event: None
            with self.assertRaisesRegex(ValueError, "distinct paths"):
                SuccessorReviewComposition(
                    runtime=runtime,
                    proposal_database_path=workflow_path,
                    materializer_database_path=str(root / "materializer.sqlite3"),
                    decision_database_path=str(root / "decisions.sqlite3"),
                    evidence_database_path=str(root / "evidence.sqlite3"),
                    proposal_authorize=allow, predecessor_scope=scope,
                    reviewer_eligible=allow, proposal_manifest_resolver=scope,
                    proposal_audit=audit, materializer_authorize=allow,
                    materializer_live_scope=scope, reviewer_info=scope,
                    materializer_manifest_resolver=scope, evidence_available=allow,
                    decision_authorize=allow, decision_review_scope=scope,
                    reviewer_task_state=lambda *args: "succeeded",
                    decision_audit=audit, evidence_authorize=allow,
                    evidence_task_state=lambda *args: "succeeded",
                    review_allows_evidence=allow, evidence_audit=audit,
                    verification_live_scope=scope, mission_authorize=allow,
                )


if __name__ == "__main__":
    unittest.main()
