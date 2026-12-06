"""Regression tests for immutable predecessor-bound successor decisions."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.cryptographic_audit import HMACSQLiteAuditLedger
from automation.successor_review_manifest import (
    canonical_manifest_digest, proposal_manifest_binding,
)

from automation.successor_review_decisions import (
    SuccessorCriterionAssessment,
    SuccessorDecisionConflict,
    SuccessorDecisionDenied,
    SuccessorReviewDecisionStore,
)


class SuccessorReviewDecisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / "yuki.sqlite3")
        self.scope = {
            "owner_id": "owner-1", "review_id": "review-new",
            "reviewer_agent_id": "reviewer", "reviewer_task_id": "task-review",
            "plan_id": "plan-1", "mission_id": "mission-1", "subtask_id": "build",
            "executor_agent_id": "builder", "supersedes_review_id": "review-old",
            "supersedes_decision_digest": "a" * 64,
            "predecessor_decision_digest": "a" * 64,
            "predecessor_outcome": "failed",
            "predecessor_evidence_refs": ("old-evidence",),
            "successor_evidence_refs": ("fresh-evidence",),
            "source_task_id": "task-source", "mission_version": 4,
            "manifest_digest": "b" * 64,
            "evidence_manifest": ((
                "criterion-1", "fresh-evidence", "c" * 64,
                "The delivered artifact meets the approved acceptance criterion.",
            ),),
        }
        self.scope["manifest_digest"] = canonical_manifest_digest(
            binding=proposal_manifest_binding(
                owner_id=self.scope["owner_id"],
                plan_id=self.scope["plan_id"],
                subtask_id=self.scope["subtask_id"],
                executor_agent_id=self.scope["executor_agent_id"],
                reviewer_agent_id=self.scope["reviewer_agent_id"],
                evidence_refs=self.scope["successor_evidence_refs"],
                supersedes_review_id=self.scope["supersedes_review_id"],
                supersedes_decision_digest=self.scope["supersedes_decision_digest"],
                source_task_id=self.scope["source_task_id"],
                mission_version=self.scope["mission_version"],
                mission_id=self.scope["mission_id"],
            ),
            manifest=self.scope["evidence_manifest"],
        )
        self.task = "succeeded"
        self.audit = []
        self.store = SuccessorReviewDecisionStore(
            self.db,
            authorize=lambda actor, action, resource: (
                actor == "reviewer" and action == "agent:review:decide"
            ) or (actor == "owner-1" and action == "agent:review:read"),
            review_scope=lambda reviewer, review: dict(self.scope),
            task_state=lambda reviewer, task: self.task,
            audit=self.audit.append,
        )
        self.assessments = (SuccessorCriterionAssessment(
            "criterion-1", "verified", ("fresh-evidence",),
            "The artifact satisfies the owner-approved criterion.",
            "The delivered artifact meets the approved acceptance criterion.",
        ),)

    def test_records_predecessor_bound_immutable_decision(self):
        decision = self.store.record(
            reviewer_agent_id="reviewer", review_id="review-new",
            assessments=self.assessments,
        )
        self.assertEqual(decision.outcome, "verified")
        self.assertEqual(decision.supersedes_review_id, "review-old")
        self.assertEqual(decision.supersedes_decision_digest, "a" * 64)
        replay = self.store.record(
            reviewer_agent_id="reviewer", review_id="review-new",
            assessments=self.assessments,
        )
        self.assertEqual(replay.decision_digest, decision.decision_digest)
        self.assertEqual(self.store.get(owner_id="owner-1", review_id="review-new"), decision)

    def test_rejects_manifest_tampering_before_accepting_assessment(self):
        approved = self.scope["evidence_manifest"][0]
        mutations = (
            ("criterion ID", ("criterion-tampered", approved[1], approved[2], approved[3])),
            ("evidence digest", (approved[0], approved[1], "d" * 64, approved[3])),
            ("acceptance statement", (approved[0], approved[1], approved[2], "Substituted acceptance text.")),
        )
        original = self.scope["evidence_manifest"]
        for label, changed_entry in mutations:
            with self.subTest(field=label):
                self.scope["evidence_manifest"] = (changed_entry,)
                with self.assertRaisesRegex(
                    SuccessorDecisionDenied, "owner-approved proposal digest",
                ):
                    self.store.record(
                        reviewer_agent_id="reviewer", review_id="review-new",
                        assessments=self.assessments,
                    )
                self.scope["evidence_manifest"] = original

    def test_rejects_mission_version_change_against_approved_manifest(self):
        self.scope["mission_version"] = 5
        with self.assertRaisesRegex(SuccessorDecisionDenied, "owner-approved proposal digest"):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=self.assessments,
            )

    def test_rejects_mission_identity_change_against_approved_manifest(self):
        self.scope["mission_id"] = "mission-2"
        with self.assertRaisesRegex(SuccessorDecisionDenied, "owner-approved proposal digest"):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=self.assessments,
            )

    def test_accepts_url_safe_workflow_task_ids(self):
        for review_id, task_id in (("review-hyphen", "-task-review"), ("review-underscore", "_task-review")):
            with self.subTest(task_id=task_id):
                self.scope["review_id"] = review_id
                self.scope["reviewer_task_id"] = task_id
                decision = self.store.record(
                    reviewer_agent_id="reviewer", review_id=review_id,
                    assessments=self.assessments,
                )
                self.assertEqual(decision.reviewer_task_id, task_id)
    def test_requires_authoritatively_succeeded_reviewer_task(self):
        self.task = "running"
        with self.assertRaises(SuccessorDecisionDenied):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=self.assessments,
            )

    def test_rejects_changed_predecessor_digest(self):
        self.scope["predecessor_decision_digest"] = "d" * 64
        with self.assertRaises(SuccessorDecisionDenied):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=self.assessments,
            )

    def test_rejects_predecessor_that_is_no_longer_eligible(self):
        self.scope["predecessor_outcome"] = "verified"
        with self.assertRaises(SuccessorDecisionDenied):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=self.assessments,
            )

    def test_rejects_reused_predecessor_evidence(self):
        self.scope["predecessor_evidence_refs"] = ("fresh-evidence",)
        with self.assertRaises(SuccessorDecisionDenied):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=self.assessments,
            )

    def test_rejects_unapproved_extra_evidence_references(self):
        extra = (SuccessorCriterionAssessment(
            "criterion-1", "verified", ("fresh-evidence", "attacker-evidence"),
            "The artifact satisfies the owner-approved criterion.",
            "The delivered artifact meets the approved acceptance criterion.",
        ),)
        with self.assertRaisesRegex(ValueError, "exactly match"):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=extra,
            )

    def test_rejects_malformed_approved_evidence_scope(self):
        self.scope["successor_evidence_refs"] = "fresh-evidence"
        with self.assertRaises(SuccessorDecisionDenied):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=self.assessments,
            )

    def test_rejects_executor_as_reviewer(self):
        self.scope["reviewer_agent_id"] = "builder"
        with self.assertRaises(SuccessorDecisionDenied):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=self.assessments,
            )

    def test_decision_rows_cannot_be_updated_or_deleted(self):
        decision = self.store.record(
            reviewer_agent_id="reviewer", review_id="review-new",
            assessments=self.assessments,
        )
        with sqlite3.connect(self.db) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "UPDATE successor_review_decisions SET outcome='failed' WHERE review_id=?",
                    (decision.review_id,),
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "DELETE FROM successor_review_decisions WHERE review_id=?",
                    (decision.review_id,),
                )

    def test_audit_sink_outage_does_not_hide_committed_decision(self):
        def unavailable(event):
            raise RuntimeError("audit sink unavailable")
        store = SuccessorReviewDecisionStore(
            self.db,
            authorize=lambda actor, action, resource: actor == "reviewer" and action == "agent:review:decide",
            review_scope=lambda reviewer, review: dict(self.scope),
            task_state=lambda reviewer, task: "succeeded",
            audit=unavailable,
        )
        decision = store.record(
            reviewer_agent_id="reviewer", review_id="review-new",
            assessments=self.assessments,
        )
        self.assertEqual(decision.outcome, "verified")
        with sqlite3.connect(self.db) as db:
            pending = db.execute(
                "SELECT COUNT(*) FROM successor_review_audit_outbox WHERE delivered_at IS NULL"
            ).fetchone()[0]
        self.assertEqual(pending, 1)

    def test_outbox_replay_is_deduplicated_by_cryptographic_audit_sink(self):
        class Keys:
            def current_integrity_key(self):
                return "audit-v1", b"k" * 32
            def get_integrity_key(self, key_id):
                return b"k" * 32

        ledger = HMACSQLiteAuditLedger(self.db, key_provider=Keys())
        store = SuccessorReviewDecisionStore(
            self.db,
            authorize=lambda actor, action, resource: actor == "reviewer" and action == "agent:review:decide",
            review_scope=lambda reviewer, review: dict(self.scope),
            task_state=lambda reviewer, task: "succeeded",
            audit=ledger.append,
        )
        store.record(
            reviewer_agent_id="reviewer", review_id="review-new",
            assessments=self.assessments,
        )
        with sqlite3.connect(self.db) as db:
            db.execute(
                "UPDATE successor_review_audit_outbox SET delivered_at=NULL WHERE event_id LIKE 'successor-decision:%'"
            )
        self.assertEqual(store.flush_audit_outbox(), 1)
        with sqlite3.connect(self.db) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM cryptographic_audit_events"
            ).fetchone()[0]
        self.assertEqual(count, 1)
        self.assertTrue(ledger.verify())

    def test_conflicting_replay_is_rejected(self):
        self.store.record(
            reviewer_agent_id="reviewer", review_id="review-new",
            assessments=self.assessments,
        )
        changed = (SuccessorCriterionAssessment(
            "criterion-1", "failed", ("fresh-evidence",),
            "It does not satisfy the criterion.",
            "The delivered artifact meets the approved acceptance criterion.",
        ),)
        with self.assertRaises(SuccessorDecisionConflict):
            self.store.record(
                reviewer_agent_id="reviewer", review_id="review-new",
                assessments=changed,
            )


if __name__ == "__main__":
    unittest.main()
