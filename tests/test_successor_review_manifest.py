"""Tests for canonical successor review manifest integrity."""
import unittest

from automation.successor_review_manifest import (
    SuccessorManifestError,
    canonical_manifest_digest,
    normalize_manifest,
)


class SuccessorReviewManifestTests(unittest.TestCase):
    def setUp(self):
        self.binding = {
            "owner_id": "owner-1", "plan_id": "plan-1",
            "subtask_id": "build", "executor_agent_id": "builder",
            "reviewer_agent_id": "reviewer", "supersedes_review_id": "review-old",
            "supersedes_decision_digest": "a" * 64,
            "source_task_id": "task-source", "mission_version": 4,
            "mission_id": "mission-1",
        }
        self.manifest = (
            ("criterion-a", "evidence-a", "b" * 64, "Artifact compiles and passes tests."),
            ("criterion-b", "evidence-b", "c" * 64, "Artifact meets the documented API contract."),
        )

    def test_order_is_canonical_and_digest_is_stable(self):
        reversed_manifest = tuple(reversed(self.manifest))
        self.assertEqual(normalize_manifest(self.manifest), normalize_manifest(reversed_manifest))
        self.assertEqual(
            canonical_manifest_digest(binding=self.binding, manifest=self.manifest),
            canonical_manifest_digest(binding=self.binding, manifest=reversed_manifest),
        )

    def test_digest_changes_when_criterion_id_changes(self):
        changed = (("criterion-x", *self.manifest[0][1:]), self.manifest[1])
        self.assertNotEqual(
            canonical_manifest_digest(binding=self.binding, manifest=self.manifest),
            canonical_manifest_digest(binding=self.binding, manifest=changed),
        )

    def test_digest_changes_when_expected_evidence_hash_changes(self):
        changed = ((self.manifest[0][0], self.manifest[0][1], "d" * 64, self.manifest[0][3]), self.manifest[1])
        self.assertNotEqual(
            canonical_manifest_digest(binding=self.binding, manifest=self.manifest),
            canonical_manifest_digest(binding=self.binding, manifest=changed),
        )

    def test_digest_changes_when_acceptance_statement_changes(self):
        changed = ((self.manifest[0][0], self.manifest[0][1], self.manifest[0][2], "A different acceptance contract."), self.manifest[1])
        self.assertNotEqual(
            canonical_manifest_digest(binding=self.binding, manifest=self.manifest),
            canonical_manifest_digest(binding=self.binding, manifest=changed),
        )

    def test_digest_binds_manifest_to_proposal_metadata(self):
        changed_binding = dict(self.binding, mission_id="mission-2")
        self.assertNotEqual(
            canonical_manifest_digest(binding=self.binding, manifest=self.manifest),
            canonical_manifest_digest(binding=changed_binding, manifest=self.manifest),
        )

    def test_digest_changes_when_mission_identity_changes(self):
        changed_binding = dict(self.binding, mission_id="mission-2")
        self.assertNotEqual(
            canonical_manifest_digest(binding=self.binding, manifest=self.manifest),
            canonical_manifest_digest(binding=changed_binding, manifest=self.manifest),
        )

    def test_rejects_duplicate_criterion_ids(self):
        duplicate = (self.manifest[0], ("criterion-a", "evidence-c", "d" * 64, "Another criterion."))
        with self.assertRaisesRegex(SuccessorManifestError, "unique"):
            normalize_manifest(duplicate)

    def test_rejects_malformed_evidence_digest(self):
        malformed = (("criterion-a", "evidence-a", "not-a-digest", "Valid statement."),)
        with self.assertRaisesRegex(SuccessorManifestError, "SHA-256"):
            normalize_manifest(malformed)

    def test_rejects_empty_binding(self):
        with self.assertRaisesRegex(SuccessorManifestError, "binding"):
            canonical_manifest_digest(binding={}, manifest=self.manifest)


if __name__ == "__main__":
    unittest.main()
