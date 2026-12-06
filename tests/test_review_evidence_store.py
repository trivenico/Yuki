"""Direct security tests for the persisted review evidence vault."""
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.review_evidence_store import (
    ReviewEvidenceDenied,
    ReviewEvidenceInvalid,
    ReviewEvidenceStore,
)


class ReviewEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.database = str(Path(temp.name) / "evidence.sqlite3")
        self.task_states = {("owner-1", "task-1"): "succeeded"}
        self.allowed_reviews = {
            ("owner-1", "review-1", "evidence-ref", hashlib.sha256(b"approved bytes").hexdigest())
        }
        self.events = []
        self.store = ReviewEvidenceStore(
            self.database,
            authorize=lambda actor, action, resource: (
                actor == "owner-1"
                and action in {"agent:evidence:write", "agent:evidence:read"}
            ),
            task_state=lambda actor, task: self.task_states.get((actor, task), "missing"),
            review_allows_evidence=lambda actor, review, ref, digest: (
                (actor, review, ref, digest) in self.allowed_reviews
            ),
            audit=lambda event: self.events.append(event),
        )

    def _register(self):
        return self.store.register(
            actor_id="owner-1", source_task_id="task-1",
            content=b"approved bytes", media_type="text/plain",
        )

    def test_resolves_exact_approved_bytes_and_metadata(self):
        evidence = self._register()
        self.allowed_reviews.add((
            "owner-1", "review-1", evidence.evidence_ref, evidence.sha256,
        ))
        resolved = self.store.resolve_for_review(
            actor_id="owner-1", review_id="review-1",
            evidence_ref=evidence.evidence_ref, expected_sha256=evidence.sha256,
        )
        self.assertEqual(resolved.content, b"approved bytes")
        self.assertEqual(resolved.metadata.source_task_id, "task-1")
        self.assertEqual(hashlib.sha256(resolved.content).hexdigest(), evidence.sha256)

    def test_rejects_evidence_outside_approved_review_membership(self):
        evidence = self._register()
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.resolve_for_review(
                actor_id="owner-1", review_id="review-other",
                evidence_ref=evidence.evidence_ref, expected_sha256=evidence.sha256,
            )

    def test_accepts_url_safe_workflow_task_ids(self):
        task_id = "_worker-task-9"
        self.task_states[("owner-1", task_id)] = "succeeded"
        evidence = self.store.register(
            actor_id="owner-1", source_task_id=task_id,
            content=b"workflow output", media_type="text/plain",
        )
        self.assertEqual(evidence.source_task_id, task_id)

    def test_rejects_cross_owner_registration_and_review_reads(self):
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.register(
                actor_id="owner-2", source_task_id="task-1",
                content=b"approved bytes", media_type="text/plain",
            )

        evidence = self._register()
        self.allowed_reviews.add((
            "owner-1", "review-1", evidence.evidence_ref, evidence.sha256,
        ))
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.resolve_for_review(
                actor_id="owner-2", review_id="review-1",
                evidence_ref=evidence.evidence_ref,
                expected_sha256=evidence.sha256,
            )

    def test_task_state_lookup_is_owner_scoped(self):
        # A task ID existing for another owner must not make it readable as
        # owner-1 merely because the identifier is known.
        self.task_states[("owner-2", "shared-task-id")] = "succeeded"
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.register(
                actor_id="owner-1", source_task_id="shared-task-id",
                content=b"cross-tenant bytes", media_type="text/plain",
            )

    def test_rejects_registration_from_non_succeeded_task(self):
        self.task_states[("owner-1", "task-1")] = "running"
        with self.assertRaises(ReviewEvidenceDenied):
            self._register()

    def test_rejects_evidence_when_producing_task_is_no_longer_succeeded(self):
        evidence = self._register()
        self.allowed_reviews.add((
            "owner-1", "review-1", evidence.evidence_ref, evidence.sha256,
        ))
        self.task_states[("owner-1", "task-1")] = "failed"
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.resolve_for_review(
                actor_id="owner-1", review_id="review-1",
                evidence_ref=evidence.evidence_ref, expected_sha256=evidence.sha256,
            )

    def test_detects_persisted_byte_corruption(self):
        evidence = self._register()
        self.allowed_reviews.add((
            "owner-1", "review-1", evidence.evidence_ref, evidence.sha256,
        ))
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE review_evidence SET content=? WHERE evidence_ref=?",
                (sqlite3.Binary(b"tampered bytes"), evidence.evidence_ref),
            )
        with self.assertRaises(ReviewEvidenceInvalid):
            self.store.resolve_for_review(
                actor_id="owner-1", review_id="review-1",
                evidence_ref=evidence.evidence_ref, expected_sha256=evidence.sha256,
            )


if __name__ == "__main__":
    unittest.main()
