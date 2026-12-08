"""Tests for immutable, task-bound independent-review decisions."""
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.cryptographic_audit import HMACSQLiteAuditLedger

from automation.independent_review_decisions import (
    IndependentReviewDecisionConflict, IndependentReviewDecisionDenied,
    IndependentReviewDecisionStore, ReviewCriterionAssessment,
)


class IndependentReviewDecisionStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.task_state = "succeeded"
        self.events = []
        self.manifest = (("accuracy", "evidence-1", "a" * 64, "The result must match the expected values."), ("coverage", "evidence-2", "b" * 64, "The report must cover all required cases."))
        self.scope = {
            "owner_id": "owner@example.com", "reviewer_agent_id": "reviewer-1",
            "reviewer_task_id": "task_abc-123",
            "manifest_digest": hashlib.sha256(b"manifest").hexdigest(),
            "evidence_manifest": self.manifest,
        }
        self.store = IndependentReviewDecisionStore(
            str(Path(temp.name) / "decisions.sqlite3"),
            authorize=lambda actor, action, resource: (
                (actor == "reviewer-1" and action == "agent:review:decide")
                or (actor == "owner-1" and action == "agent:review:read")
            ),
            review_scope=lambda reviewer, review: dict(self.scope),
            task_state=lambda reviewer, task: self.task_state,
            audit=self.events.append,
        )

    def _assessments(self, first="verified", second="verified"):
        return (
            ReviewCriterionAssessment("accuracy", first, ("evidence-1",), "The cited evidence supports this criterion.", "The result must match the expected values."),
            ReviewCriterionAssessment("coverage", second, ("evidence-2",), "The cited evidence covers the required scope.", "The report must cover all required cases."),
        )

    def test_owner_rejects_embedded_nul(self):
        with self.assertRaises(ValueError):
            self.store.get(owner_id="owner\x00@example.com", review_id="review-1")

    def test_records_one_immutable_task_bound_decision(self):
        result = self.store.record(reviewer_agent_id="reviewer-1", review_id="review-1", assessments=self._assessments())
        self.assertEqual(result.outcome, "verified")
        self.assertEqual(result.reviewer_task_id, "task_abc-123")
        self.assertEqual(self.store.get(owner_id="owner-1", review_id="review-1"), result)

    def test_replay_is_idempotent_but_changed_decision_conflicts(self):
        first = self.store.record(reviewer_agent_id="reviewer-1", review_id="review-1", assessments=self._assessments())
        again = self.store.record(reviewer_agent_id="reviewer-1", review_id="review-1", assessments=self._assessments())
        self.assertEqual(first.decision_digest, again.decision_digest)
        with self.assertRaises(IndependentReviewDecisionConflict):
            self.store.record(reviewer_agent_id="reviewer-1", review_id="review-1", assessments=self._assessments(first="failed"))

    def test_assessment_must_repeat_exact_approved_statement(self):
        assessments = list(self._assessments())
        assessments[0] = ReviewCriterionAssessment(
            "accuracy", "verified", ("evidence-1",), "Evidence supports it.",
            "A different criterion statement.",
        )
        with self.assertRaises(ValueError):
            self.store.record(reviewer_agent_id="reviewer-1", review_id="review-tampered", assessments=assessments)

    def test_task_must_be_succeeded(self):
        self.task_state = "running"
        with self.assertRaises(IndependentReviewDecisionDenied):
            self.store.record(reviewer_agent_id="reviewer-1", review_id="review-1", assessments=self._assessments())

    def test_only_bound_reviewer_can_record(self):
        with self.assertRaises(IndependentReviewDecisionDenied):
            self.store.record(reviewer_agent_id="other-agent", review_id="review-1", assessments=self._assessments())

    def test_assessments_must_cover_exact_criteria_and_evidence(self):
        with self.assertRaises(ValueError):
            self.store.record(
                reviewer_agent_id="reviewer-1", review_id="review-1",
                assessments=(ReviewCriterionAssessment("accuracy", "verified", ("evidence-1",), "Only one criterion.", "The result must match the expected values."),
                ),
            )
        with self.assertRaises(ValueError):
            self.store.record(
                reviewer_agent_id="reviewer-1", review_id="review-1",
                assessments=(
                    ReviewCriterionAssessment("accuracy", "verified", ("other-evidence",), "Wrong evidence.", "The result must match the expected values."),
                    ReviewCriterionAssessment("coverage", "verified", ("evidence-2",), "Coverage.", "The report must cover all required cases."),
                ),
            )

    def test_outcome_is_derived_not_caller_supplied(self):
        failed = self.store.record(reviewer_agent_id="reviewer-1", review_id="review-failed", assessments=self._assessments(first="failed"))
        self.assertEqual(failed.outcome, "failed")
        insufficient = self.store.record(reviewer_agent_id="reviewer-1", review_id="review-insufficient", assessments=self._assessments(second="evidence_insufficient"))
        self.assertEqual(insufficient.outcome, "evidence_insufficient")

    def test_decision_commit_survives_audit_sink_failure_and_retries(self):
        attempts = []
        def flaky_audit(event):
            attempts.append(dict(event))
            if len(attempts) == 1:
                raise RuntimeError("audit sink temporarily unavailable")
        self.store._audit = flaky_audit
        result = self.store.record(
            reviewer_agent_id="reviewer-1", review_id="review-audit-retry",
            assessments=self._assessments(),
        )
        self.assertEqual(result.outcome, "verified")
        self.assertEqual(self.store.get(owner_id="owner-1", review_id="review-audit-retry"), result)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.store.flush_audit_outbox(), 1)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0]["event_id"], attempts[1]["event_id"])
        self.assertNotIn("rationale", attempts[1])
        self.assertNotIn("evidence_refs", attempts[1])

    def test_idempotent_replay_does_not_duplicate_decision_or_leak_assessment(self):
        first = self.store.record(
            reviewer_agent_id="reviewer-1", review_id="review-replay-outbox",
            assessments=self._assessments(),
        )
        again = self.store.record(
            reviewer_agent_id="reviewer-1", review_id="review-replay-outbox",
            assessments=self._assessments(),
        )
        self.assertEqual(first.decision_id, again.decision_id)
        self.assertEqual(first.decision_digest, again.decision_digest)
        self.assertTrue(all("rationale" not in event and "evidence_refs" not in event for event in self.events))
        self.assertTrue(all(event.get("event_id") for event in self.events))

    def test_outbox_retry_is_idempotent_with_cryptographic_audit_sink(self):
        class Keys:
            def current_integrity_key(self):
                return "audit-v1", b"k" * 32
            def get_integrity_key(self, key_id):
                return b"k" * 32

        ledger = HMACSQLiteAuditLedger(self.store.database_path, key_provider=Keys())
        self.store._audit = ledger.append
        self.store.record(
            reviewer_agent_id="reviewer-1", review_id="review-ledger-outbox",
            assessments=self._assessments(),
        )
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE independent_review_decision_audit_outbox "
                "SET delivered_at=NULL WHERE resource='review-ledger-outbox' AND outcome='recorded'"
            )
        self.assertEqual(self.store.flush_audit_outbox(), 1)
        with sqlite3.connect(self.store.database_path) as db:
            count = db.execute("SELECT COUNT(*) FROM cryptographic_audit_events").fetchone()[0]
        self.assertEqual(count, 1)
        self.assertTrue(ledger.verify())

    def test_audit_never_contains_assessment_rationale(self):
        self.store.record(reviewer_agent_id="reviewer-1", review_id="review-1", assessments=self._assessments())
        self.assertTrue(self.events)
        self.assertTrue(all("rationale" not in event and "evidence" not in event for event in self.events))


if __name__ == "__main__":
    unittest.main()
