"""Tests for owner-authorized, predecessor-bound successor reviews."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.independent_review_successors import (
    ReviewSuccessorConflict, ReviewSuccessorProposalStore,
)


class ReviewSuccessorProposalStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scope = {
            "owner_id": "owner-1", "mission_id": "mission-1", "plan_id": "plan-1", "subtask_id": "build",
            "review_id": "review-old", "decision_digest": "a" * 64,
            "outcome": "failed", "evidence_refs": ("evidence-old",),
            "executor_agent_id": "builder", "source_task_id": "task-source", "mission_version": 7,
            "source_task_state": "succeeded",
        }
        self.events = []
        self.store = ReviewSuccessorProposalStore(
            str(Path(temp.name) / "successors.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor == "owner-1" and action in {
                    "agent:review:reopen", "agent:review:read",
                }
            ),
            predecessor_scope=lambda owner, review: dict(self.scope),
            reviewer_eligible=lambda owner, reviewer, executor: reviewer == "independent-reviewer" and reviewer != executor,
            manifest_resolver=lambda owner, predecessor, refs: tuple((f"criterion-{index + 1}", ref, "b" * 64, f"Acceptance statement for {ref}.") for index, ref in enumerate(refs)),
            audit=self.events.append,
        )

    def _create(self, **overrides):
        args = {
            "owner_id": "owner-1", "supersedes_review_id": "review-old",
            "executor_agent_id": "builder", "reviewer_agent_id": "independent-reviewer",
            "evidence_refs": ("evidence-new-1", "evidence-new-2"),
            "idempotency_key": "correction-1", "confirm": True,
        }
        args.update(overrides)
        return self.store.create(**args)

    def test_accepts_url_safe_workflow_task_ids(self):
        self.scope["source_task_id"] = "_worker-task-9"
        proposal = self._create(idempotency_key="url-safe-source-task")
        self.assertEqual(proposal.source_task_id, "_worker-task-9")

    def test_owner_confirmed_successor_binds_predecessor_and_fresh_evidence(self):
        proposal = self._create()
        self.assertEqual(proposal.status, "pending_approval")
        self.assertEqual(proposal.supersedes_review_id, "review-old")
        self.assertEqual(proposal.supersedes_decision_digest, "a" * 64)
        self.assertNotEqual(proposal.manifest_digest, "a" * 64)
        self.assertEqual(proposal.evidence_refs, ("evidence-new-1", "evidence-new-2"))
        approved = self.store.approve(
            owner_id="owner-1", successor_review_id=proposal.successor_review_id,
            expected_digest=proposal.manifest_digest, expected_version=1, confirm=True,
        )
        self.assertEqual(approved.status, "approved_pending_task")
        self.assertEqual(approved.version, 2)
        self.assertEqual(approved.approved_by, "owner-1")

    def test_executor_is_derived_from_trusted_predecessor_scope(self):
        proposal = self.store.create(
            owner_id="owner-1", supersedes_review_id="review-old",
            reviewer_agent_id="independent-reviewer",
            evidence_refs=("fresh-derived-executor",),
            idempotency_key="derived-executor", confirm=True,
        )
        self.assertEqual(proposal.executor_agent_id, "builder")

    def test_requires_explicit_confirmation_and_dedicated_owner_permission(self):
        with self.assertRaises(ValueError):
            self._create(confirm=False)
        denied = ReviewSuccessorProposalStore(
            self.store.database_path,
            authorize=lambda actor, action, resource: False,
            predecessor_scope=lambda owner, review: dict(self.scope),
            reviewer_eligible=lambda owner, reviewer, executor: True,
            manifest_resolver=lambda owner, predecessor, refs: tuple((f"criterion-{index + 1}", ref, "b" * 64, f"Acceptance statement for {ref}.") for index, ref in enumerate(refs)),
            audit=self.events.append,
        )
        with self.assertRaises(PermissionError):
            denied.create(
                owner_id="owner-1", supersedes_review_id="review-old",
                executor_agent_id="builder", reviewer_agent_id="independent-reviewer",
                evidence_refs=("evidence-new",), idempotency_key="denied", confirm=True,
            )

    def test_rejects_reused_evidence_and_verified_predecessor(self):
        with self.assertRaises(ValueError):
            self._create(evidence_refs=("evidence-old",))
        self.scope["outcome"] = "verified"
        with self.assertRaises(ReviewSuccessorConflict):
            self._create(idempotency_key="verified-predecessor")

    def test_only_one_successor_can_claim_a_predecessor(self):
        first = self._create()
        with self.assertRaises(ReviewSuccessorConflict):
            self._create(idempotency_key="competing-successor")
        replay = self._create()
        self.assertEqual(replay.successor_review_id, first.successor_review_id)

    def test_approval_revalidates_predecessor_digest_and_mission_version(self):
        proposal = self._create()
        self.scope["decision_digest"] = "b" * 64
        with self.assertRaises(ReviewSuccessorConflict):
            self.store.approve(
                owner_id="owner-1", successor_review_id=proposal.successor_review_id,
                expected_digest=proposal.manifest_digest, expected_version=1, confirm=True,
            )

    def test_approval_rejects_mission_identity_change(self):
        proposal = self._create()
        self.scope["mission_id"] = "mission-2"
        with self.assertRaises(ReviewSuccessorConflict):
            self.store.approve(
                owner_id="owner-1", successor_review_id=proposal.successor_review_id,
                expected_digest=proposal.manifest_digest, expected_version=1, confirm=True,
            )

    def test_owner_approval_rejects_manifest_mutation(self):
        proposal = self._create()
        self.store._manifest_resolver = lambda owner, predecessor, refs: tuple(
            (f"criterion-{index + 1}", ref, "c" * 64, f"Changed acceptance for {ref}.")
            for index, ref in enumerate(refs)
        )
        with self.assertRaises(ReviewSuccessorConflict):
            self.store.approve(
                owner_id="owner-1", successor_review_id=proposal.successor_review_id,
                expected_digest=proposal.manifest_digest, expected_version=1, confirm=True,
            )

    def test_rejects_reviewer_who_is_no_longer_eligible(self):
        ineligible = ReviewSuccessorProposalStore(
            self.store.database_path,
            authorize=lambda actor, action, resource: actor == "owner-1",
            predecessor_scope=lambda owner, review: dict(self.scope),
            reviewer_eligible=lambda owner, reviewer, executor: False,
            manifest_resolver=lambda owner, predecessor, refs: tuple((f"criterion-{index + 1}", ref, "b" * 64, f"Acceptance statement for {ref}.") for index, ref in enumerate(refs)),
            audit=self.events.append,
        )
        with self.assertRaises(ReviewSuccessorConflict):
            ineligible.create(
                owner_id="owner-1", supersedes_review_id="review-old",
                executor_agent_id="builder", reviewer_agent_id="independent-reviewer",
                evidence_refs=("evidence-new",), idempotency_key="ineligible", confirm=True,
            )

    def test_proposal_binding_is_immutable_and_records_cannot_be_deleted(self):
        proposal = self._create()
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "UPDATE independent_review_successors SET reviewer_agent_id=? WHERE successor_review_id=?",
                    ("attacker", proposal.successor_review_id),
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "DELETE FROM independent_review_successors WHERE successor_review_id=?",
                    (proposal.successor_review_id,),
                )
        persisted = self.store.get(
            owner_id="owner-1", successor_review_id=proposal.successor_review_id,
        )
        self.assertEqual(persisted.reviewer_agent_id, "independent-reviewer")

    def test_invalid_lifecycle_transition_is_rejected_at_database_layer(self):
        proposal = self._create()
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "invalid successor"):
                db.execute("""
                    UPDATE independent_review_successors
                    SET status='rejected', version=version+1
                    WHERE successor_review_id=?
                """, (proposal.successor_review_id,))

    def test_legacy_schema_migrates_but_unmanifested_rows_fail_closed(self):
        legacy_path = str(Path(self.store.database_path).with_name("legacy.sqlite3"))
        with sqlite3.connect(legacy_path) as db:
            db.execute("""
                CREATE TABLE independent_review_successors (
                    successor_review_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL, plan_id TEXT NOT NULL, subtask_id TEXT NOT NULL,
                    executor_agent_id TEXT NOT NULL, reviewer_agent_id TEXT NOT NULL,
                    evidence_refs_json TEXT NOT NULL, manifest_digest TEXT NOT NULL,
                    supersedes_review_id TEXT NOT NULL UNIQUE,
                    supersedes_decision_digest TEXT NOT NULL, source_task_id TEXT NOT NULL,
                    mission_version INTEGER NOT NULL, idempotency_key TEXT NOT NULL,
                    status TEXT NOT NULL, version INTEGER NOT NULL, created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL, approved_by TEXT, approved_at TEXT,
                    UNIQUE(owner_id, idempotency_key),
                    UNIQUE(owner_id, plan_id, subtask_id, manifest_digest)
                )
            """)
            db.execute("""
                INSERT INTO independent_review_successors VALUES (
                    'legacy-successor', 'owner-1', 'plan-1', 'build', 'builder',
                    'independent-reviewer', '["evidence-new"]', ?, 'review-old',
                    ?, 'task-source', 7, 'legacy-idem', 'pending_approval', 1,
                    '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', NULL, NULL
                )
            """, ("d" * 64, "a" * 64))
        migrated = ReviewSuccessorProposalStore(
            legacy_path,
            authorize=lambda actor, action, resource: actor == "owner-1",
            predecessor_scope=lambda owner, review: dict(self.scope),
            reviewer_eligible=lambda owner, reviewer, executor: True,
            manifest_resolver=lambda owner, predecessor, refs: tuple(
                (f"criterion-{index + 1}", ref, "b" * 64, f"Acceptance statement for {ref}.")
                for index, ref in enumerate(refs)
            ),
            audit=self.events.append,
        )
        with sqlite3.connect(legacy_path) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(independent_review_successors)")}
        self.assertIn("evidence_manifest_json", columns)
        with self.assertRaisesRegex(ReviewSuccessorConflict, "fail closed"):
            migrated.get(owner_id="owner-1", successor_review_id="legacy-successor")

    def test_legacy_proposal_without_persisted_manifest_fails_closed(self):
        proposal = self._create()
        with sqlite3.connect(self.store.database_path) as db:
            db.execute("DROP TRIGGER trg_review_successor_immutable_fields")
            db.execute(
                "UPDATE independent_review_successors SET evidence_manifest_json=NULL WHERE successor_review_id=?",
                (proposal.successor_review_id,),
            )
        reopened = ReviewSuccessorProposalStore(
            self.store.database_path,
            authorize=lambda actor, action, resource: actor == "owner-1",
            predecessor_scope=lambda owner, review: dict(self.scope),
            reviewer_eligible=lambda owner, reviewer, executor: True,
            manifest_resolver=lambda owner, predecessor, refs: tuple(
                (f"criterion-{index + 1}", ref, "b" * 64, f"Acceptance statement for {ref}.")
                for index, ref in enumerate(refs)
            ),
            audit=self.events.append,
        )
        with self.assertRaisesRegex(ReviewSuccessorConflict, "fail closed"):
            reopened.get(
                owner_id="owner-1", successor_review_id=proposal.successor_review_id,
            )

    def test_reviewer_eligibility_callback_errors_fail_closed(self):
        def broken(owner, reviewer, executor):
            raise RuntimeError("registry unavailable")
        guarded = ReviewSuccessorProposalStore(
            self.store.database_path,
            authorize=lambda actor, action, resource: actor == "owner-1",
            predecessor_scope=lambda owner, review: dict(self.scope),
            reviewer_eligible=broken,
            manifest_resolver=lambda owner, predecessor, refs: tuple((f"criterion-{index + 1}", ref, "b" * 64, f"Acceptance statement for {ref}.") for index, ref in enumerate(refs)),
            audit=self.events.append,
        )
        with self.assertRaises(ReviewSuccessorConflict):
            guarded.create(
                owner_id="owner-1", supersedes_review_id="review-old",
                executor_agent_id="builder", reviewer_agent_id="independent-reviewer",
                evidence_refs=("evidence-new",), idempotency_key="callback-error", confirm=True,
            )

    def test_audit_sink_outage_does_not_hide_committed_proposal(self):
        def unavailable(event):
            raise RuntimeError("audit sink unavailable")
        store = ReviewSuccessorProposalStore(
            self.store.database_path,
            authorize=lambda actor, action, resource: actor == "owner-1",
            predecessor_scope=lambda owner, review: dict(self.scope),
            reviewer_eligible=lambda owner, reviewer, executor: reviewer == "independent-reviewer",
            manifest_resolver=lambda owner, predecessor, refs: tuple((f"criterion-{index + 1}", ref, "b" * 64, f"Acceptance statement for {ref}.") for index, ref in enumerate(refs)),
            audit=unavailable,
        )
        proposal = store.create(
            owner_id="owner-1", supersedes_review_id="review-old",
            executor_agent_id="builder", reviewer_agent_id="independent-reviewer",
            evidence_refs=("fresh-evidence",), idempotency_key="audit-outage", confirm=True,
        )
        self.assertEqual(proposal.status, "pending_approval")
        with sqlite3.connect(self.store.database_path) as db:
            pending = db.execute(
                "SELECT COUNT(*) FROM review_successor_audit_outbox WHERE delivered_at IS NULL"
            ).fetchone()[0]
        self.assertEqual(pending, 1)
        delivered = []
        recovery = ReviewSuccessorProposalStore(
            self.store.database_path,
            authorize=lambda actor, action, resource: True,
            predecessor_scope=lambda owner, review: dict(self.scope),
            reviewer_eligible=lambda owner, reviewer, executor: True,
            manifest_resolver=lambda owner, predecessor, refs: tuple((f"criterion-{index + 1}", ref, "b" * 64, f"Acceptance statement for {ref}.") for index, ref in enumerate(refs)),
            audit=delivered.append,
        )
        self.assertEqual(recovery.flush_audit_outbox(), 1)
        self.assertEqual(delivered[0]["successor_review_id"], proposal.successor_review_id)

    def test_owner_scope_and_version_are_enforced(self):
        proposal = self._create()
        with self.assertRaises(PermissionError):
            self.store.get(owner_id="owner-2", successor_review_id=proposal.successor_review_id)
        with self.assertRaises(ReviewSuccessorConflict):
            self.store.approve(
                owner_id="owner-1", successor_review_id=proposal.successor_review_id,
                expected_digest=proposal.manifest_digest, expected_version=2, confirm=True,
            )


if __name__ == "__main__":
    unittest.main()
