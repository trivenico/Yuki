import sqlite3
import unittest

from automation.mission_conflict_resolution import (
    MissionConflictResolutionStore, MissionResolutionConflict,
)
from test_mission_review_store import MissionReviewStoreFixture


class MissionConflictResolutionTests(MissionReviewStoreFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.submit("security-reviewer", "agree", "resolution-review-001")
        self.submit("qa-reviewer", "disagree", "resolution-review-002")
        self.review_report = self.store.report(actor_id="alice", snapshot_id=self.snapshot_id)
        self.selected = next(
            item["review_id"] for item in self.review_report["reviews"]
            if item["disposition"] == "agree"
        )
        self.resolutions = MissionConflictResolutionStore(
            self.store,
            authorize=lambda actor, action, mission: (
                actor == "alice" and action in {
                    "mission:conflict:resolve", "mission:conflict:read",
                }
            ),
            human_authorized=lambda actor, mission, snapshot: (
                actor == "alice" and mission == "review-mission"
                and snapshot == self.snapshot_id
            ),
        )

    def test_human_resolution_preserves_source_dissent_and_is_not_approval(self):
        result = self.resolutions.resolve(
            actor_id="alice", snapshot_id=self.snapshot_id,
            decision="select_assessment", selected_review_id=self.selected,
            rationale="Human reviewer selected this assessment for the next workflow step.",
            idempotency_key="human-resolution-001",
        )
        report = self.resolutions.report(actor_id="alice", snapshot_id=self.snapshot_id)
        self.assertFalse(result["replayed"])
        self.assertEqual(len(report["specialist_reviews"]), 2)
        self.assertEqual(report["resolutions"][0]["selected_review_id"], self.selected)
        self.assertTrue(report["dissent_preserved"])
        self.assertFalse(report["source_reviews_modified"])
        self.assertFalse(report["externally_verified"])
        self.assertFalse(report["approval_granted"])

    def test_idempotent_replay_and_conflicting_key_reuse(self):
        args = dict(
            actor_id="alice", snapshot_id=self.snapshot_id, decision="defer",
            selected_review_id=None, rationale="Defer pending human follow-up.",
            idempotency_key="human-resolution-002",
        )
        first = self.resolutions.resolve(**args)
        replay = self.resolutions.resolve(**args)
        self.assertEqual(first["resolution_id"], replay["resolution_id"])
        self.assertTrue(replay["replayed"])
        with self.assertRaises(MissionResolutionConflict):
            self.resolutions.resolve(**{**args, "decision": "request_more_evidence"})

    def test_only_snapshot_review_can_be_selected(self):
        with self.assertRaises(ValueError):
            self.resolutions.resolve(
                actor_id="alice", snapshot_id=self.snapshot_id,
                decision="select_assessment", selected_review_id="0" * 32,
                rationale="Invalid review selection.", idempotency_key="human-resolution-003",
            )

    def test_human_authorization_fails_closed(self):
        denied = MissionConflictResolutionStore(
            self.store,
            authorize=lambda *args: True,
            human_authorized=lambda *args: False,
        )
        with self.assertRaises(PermissionError):
            denied.resolve(
                actor_id="alice", snapshot_id=self.snapshot_id,
                decision="defer", selected_review_id=None,
                rationale="Unauthorized attempt.", idempotency_key="human-resolution-004",
            )

    def test_cannot_resolve_snapshot_without_conflict(self):
        other = self.evidence.capture(
            actor_id="alice", mission_id="review-mission",
            idempotency_key="resolution-snapshot-clean",
        )
        with self.assertRaises(ValueError):
            self.resolutions.resolve(
                actor_id="alice", snapshot_id=other["snapshot_id"],
                decision="defer", selected_review_id=None,
                rationale="No conflict exists.", idempotency_key="human-resolution-005",
            )

    def test_resolution_rows_are_append_only(self):
        self.resolutions.resolve(
            actor_id="alice", snapshot_id=self.snapshot_id,
            decision="defer", selected_review_id=None,
            rationale="Preserve conflict for later.", idempotency_key="human-resolution-006",
        )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.resolutions._connect() as db:
                db.execute("UPDATE mission_conflict_resolutions SET rationale='tampered'")

    def test_review_rows_remain_unchanged(self):
        before = self.store.report(actor_id="alice", snapshot_id=self.snapshot_id)["reviews"]
        self.resolutions.resolve(
            actor_id="alice", snapshot_id=self.snapshot_id,
            decision="request_more_evidence", selected_review_id=None,
            rationale="Collect additional independent evidence.", idempotency_key="human-resolution-007",
        )
        after = self.store.report(actor_id="alice", snapshot_id=self.snapshot_id)["reviews"]
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
