"""Tests for mandatory trusted-adapter successor-review composition."""
import tempfile
import unittest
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
