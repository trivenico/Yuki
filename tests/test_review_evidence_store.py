"""Security tests for owner-scoped immutable independent-review evidence."""
import hashlib
import tempfile
import unittest
from pathlib import Path

from automation.review_evidence_store import (
    ReviewEvidenceDenied, ReviewEvidenceInvalid, ReviewEvidenceStore,
)


class ReviewEvidenceStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.states = {"task-a": "succeeded", "task-b": "running"}
        self.allowed_refs = set()
        self.events = []
        self.store = ReviewEvidenceStore(
            str(Path(temp.name) / "evidence.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor == "owner-a" and action in {"agent:evidence:write", "agent:evidence:read"}
            ),
            task_state=lambda actor, task: self.states[task],
            review_allows_evidence=lambda actor, review, ref, digest: (
                actor == "owner-a" and review == "review-1" and (ref, digest) in self.allowed_refs
            ),
            audit=self.events.append,
        )

    def _register(self, content=b"# report\nresult: pass\n"):
        return self.store.register(
            actor_id="owner-a", source_task_id="task-a",
            content=content, media_type="text/markdown",
        )

    def test_availability_check_does_not_require_byte_resolution(self):
        content = b"available evidence"
        item = self._register(content)
        self.allowed_refs.add((item.evidence_ref, item.sha256))
        self.assertTrue(self.store.has_for_review(
            actor_id="owner-a", review_id="review-1",
            evidence_ref=item.evidence_ref, expected_sha256=item.sha256,
        ))
        self.assertFalse(self.store.has_for_review(
            actor_id="owner-a", review_id="review-1",
            evidence_ref=item.evidence_ref, expected_sha256="0" * 64,
        ))

    def test_register_and_resolve_exact_approved_manifest_item(self):
        content = b"# report\nresult: pass\n"
        item = self._register(content)
        digest = hashlib.sha256(content).hexdigest()
        self.allowed_refs.add((item.evidence_ref, digest))
        resolved = self.store.resolve_for_review(
            actor_id="owner-a", review_id="review-1",
            evidence_ref=item.evidence_ref, expected_sha256=digest,
        )
        self.assertEqual(resolved.content, content)
        self.assertEqual(resolved.metadata.sha256, digest)

    def test_context_byte_budget_is_checked_before_content_resolution(self):
        content = b"too much evidence"
        item = self._register(content)
        self.allowed_refs.add((item.evidence_ref, item.sha256))
        with self.assertRaises(ReviewEvidenceInvalid):
            self.store.resolve_for_review(
                actor_id="owner-a", review_id="review-1",
                evidence_ref=item.evidence_ref, expected_sha256=item.sha256,
                max_bytes=len(content) - 1,
            )

    def test_duplicate_registration_is_idempotent(self):
        self.assertEqual(self._register().evidence_ref, self._register().evidence_ref)

    def test_nonterminal_source_task_is_rejected(self):
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.register(
                actor_id="owner-a", source_task_id="task-b",
                content=b"not complete", media_type="text/plain",
            )

    def test_other_owner_cannot_register_or_read(self):
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.register(
                actor_id="owner-b", source_task_id="task-a",
                content=b"private", media_type="text/plain",
            )

    def test_reference_not_in_approved_manifest_is_denied(self):
        item = self._register()
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.resolve_for_review(
                actor_id="owner-a", review_id="review-1",
                evidence_ref=item.evidence_ref, expected_sha256=item.sha256,
            )

    def test_wrong_expected_digest_fails_stored_integrity_check(self):
        item = self._register()
        self.allowed_refs.add((item.evidence_ref, "0" * 64))
        with self.assertRaises(ReviewEvidenceInvalid):
            self.store.resolve_for_review(
                actor_id="owner-a", review_id="review-1",
                evidence_ref=item.evidence_ref, expected_sha256="0" * 64,
            )

    def test_source_task_must_remain_succeeded_at_read_time(self):
        item = self._register()
        self.allowed_refs.add((item.evidence_ref, item.sha256))
        self.states["task-a"] = "failed"
        with self.assertRaises(ReviewEvidenceDenied):
            self.store.resolve_for_review(
                actor_id="owner-a", review_id="review-1",
                evidence_ref=item.evidence_ref, expected_sha256=item.sha256,
            )

    def test_same_digest_cannot_be_relabelled_with_another_media_type(self):
        content = b"same immutable bytes"
        self.store.register(actor_id="owner-a", source_task_id="task-a", content=content, media_type="text/plain")
        with self.assertRaises(ReviewEvidenceInvalid):
            self.store.register(actor_id="owner-a", source_task_id="task-a", content=content, media_type="text/markdown")

    def test_rejects_unsupported_media_types_and_invalid_json(self):
        for media_type in ("application/octet-stream", "text/html", "https://example.com"):
            with self.subTest(media_type=media_type):
                with self.assertRaises(ReviewEvidenceInvalid):
                    self.store.register(
                        actor_id="owner-a", source_task_id="task-a",
                        content=b"content", media_type=media_type,
                    )
        with self.assertRaises(ReviewEvidenceInvalid):
            self.store.register(
                actor_id="owner-a", source_task_id="task-a",
                content=b"{invalid", media_type="application/json",
            )

    def test_audit_is_metadata_only(self):
        self._register(b"do not put this in audit")
        self.assertTrue(self.events)
        self.assertTrue(all("content" not in event and "sha256" not in event for event in self.events))
        self.assertTrue(all("do not put this in audit" not in str(event) for event in self.events))


if __name__ == "__main__":
    unittest.main()
