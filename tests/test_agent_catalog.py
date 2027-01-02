import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from automation.agent_catalog import (
    AgentManifestConflict, AgentManifestIntegrityError, AgentManifestStore,
)


class AgentManifestStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = AgentManifestStore(str(Path(self.tmp.name) / "catalog.sqlite3"))
        self.now = datetime(2026, 12, 7, tzinfo=timezone.utc)
        self.manifest = {
            "agent_id": "research",
            "name": "Research specialist",
            "version": "1.2.0",
            "capabilities": ["research", "summarize"],
            "action": "emit",
            "permissions": ["web:read"],
        }

    def test_catalog_rejects_naive_timestamps_for_all_transitions(self):
        naive = datetime(2027, 1, 2, 12, 0, 0)
        manifest = self.valid_manifest()
        with self.assertRaisesRegex(ValueError, "timestamp_must_be_timezone_aware"):
            self.store.submit(owner_id="owner-1", manifest=manifest, now=naive)

        submitted = self.store.submit(owner_id="owner-1", manifest=manifest)
        with self.assertRaisesRegex(ValueError, "timestamp_must_be_timezone_aware"):
            self.store.review(
                reviewer_id="reviewer-1", agent_id=manifest["agent_id"],
                version=manifest["version"], expected_digest=submitted["digest"],
                approve=True, now=naive,
            )

        approved = self.store.review(
            reviewer_id="reviewer-1", agent_id=manifest["agent_id"],
            version=manifest["version"], expected_digest=submitted["digest"],
            approve=True,
        )
        with self.assertRaisesRegex(ValueError, "timestamp_must_be_timezone_aware"):
            self.store.revoke(
                reviewer_id="reviewer-1", agent_id=manifest["agent_id"],
                version=manifest["version"], expected_digest=approved["digest"],
                now=naive,
            )

    def test_submit_creates_pending_immutable_version_with_canonical_digest(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        self.assertEqual(submitted["state"], "pending")
        self.assertEqual(len(submitted["digest"]), 64)
        self.assertEqual(submitted["manifest"]["capabilities"], ["research", "summarize"])
        self.assertEqual(
            self.store.get(agent_id="research", version="1.2.0")["digest"],
            submitted["digest"],
        )

    def test_duplicate_version_is_rejected(self):
        self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        with self.assertRaises(AgentManifestConflict):
            self.store.submit(owner_id="owner-b", manifest=self.manifest, now=self.now)

    def test_review_requires_expected_digest_and_pending_state(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        with self.assertRaises(AgentManifestConflict):
            self.store.review(
                reviewer_id="reviewer", agent_id="research", version="1.2.0",
                expected_digest="0" * 64, approve=True, now=self.now,
            )
        approved = self.store.review(
            reviewer_id="reviewer", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        self.assertEqual(approved["state"], "approved")
        self.assertEqual(approved["reviewed_by"], "reviewer")
        with self.assertRaises(AgentManifestConflict):
            self.store.review(
                reviewer_id="reviewer", agent_id="research", version="1.2.0",
                expected_digest=submitted["digest"], approve=False, now=self.now,
            )

    def test_rejection_is_terminal_revoked_state(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        revoked = self.store.review(
            reviewer_id="reviewer", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], approve=False, now=self.now,
        )
        self.assertEqual(revoked["state"], "revoked")

    def test_manifest_content_is_canonical_across_list_order(self):
        other = dict(self.manifest)
        other["capabilities"] = list(reversed(other["capabilities"]))
        other["permissions"] = list(reversed(other["permissions"]))
        second_store = AgentManifestStore(str(Path(self.tmp.name) / "second.sqlite3"))
        a = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        b = second_store.submit(owner_id="owner-a", manifest=other, now=self.now)
        self.assertEqual(a["digest"], b["digest"])

    def test_owner_and_state_filters_are_bounded(self):
        self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        other = dict(self.manifest, agent_id="writer", version="2.0.0")
        self.store.submit(owner_id="owner-b", manifest=other, now=self.now)
        self.assertEqual(len(self.store.list(owner_id="owner-a")), 1)
        self.assertEqual(len(self.store.list(state="pending")), 2)
        with self.assertRaises(ValueError):
            self.store.list(limit=201)
        with self.assertRaises(ValueError):
            self.store.list(state="unknown")

    def test_rejects_non_emit_actions_and_unbounded_manifests(self):
        invalid = dict(self.manifest, action="execute")
        with self.assertRaises(ValueError):
            self.store.submit(owner_id="owner-a", manifest=invalid)
        invalid = dict(self.manifest, version="01.2.0")
        with self.assertRaises(ValueError):
            self.store.submit(owner_id="owner-a", manifest=invalid)
        invalid = dict(self.manifest, capabilities=[])
        with self.assertRaises(ValueError):
            self.store.submit(owner_id="owner-a", manifest=invalid)
        invalid = dict(self.manifest, unexpected="field")
        with self.assertRaises(ValueError):
            self.store.submit(owner_id="owner-a", manifest=invalid)

    def test_rejects_unhashable_capabilities_permissions_and_actions(self):
        for field, value in (
            ("capabilities", [{"unexpected": "object"}]),
            ("permissions", [{"unexpected": "object"}]),
            ("action", ["emit"]),
        ):
            invalid = dict(self.manifest, **{field: value})
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.store.submit(owner_id="owner-a", manifest=invalid)

    def test_manifest_submission_and_review_are_durable_after_reopen(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        reopened = AgentManifestStore(str(Path(self.tmp.name) / "catalog.sqlite3"))
        self.assertEqual(
            reopened.get(agent_id="research", version="1.2.0")["digest"],
            submitted["digest"],
        )
        reviewed = reopened.review(
            reviewer_id="reviewer", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        reopened_again = AgentManifestStore(str(Path(self.tmp.name) / "catalog.sqlite3"))
        self.assertEqual(
            reopened_again.get(agent_id="research", version="1.2.0")["state"],
            "approved",
        )
        self.assertEqual(reviewed["state"], "approved")

    def test_unhashable_state_filter_returns_validation_error(self):
        with self.assertRaises(ValueError):
            self.store.list(state=["pending"])

    def test_manifest_audit_is_durable_and_tracks_review_and_revocation(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        self.store.review(
            reviewer_id="reviewer", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        self.store.revoke(
            reviewer_id="admin", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], now=self.now,
        )
        reopened = AgentManifestStore(str(Path(self.tmp.name) / "catalog.sqlite3"))
        events = reopened.audit(owner_id="owner-a", agent_id="research", version="1.2.0")
        self.assertEqual(
            [event["action"] for event in events],
            ["submitted", "approved", "revoked"],
        )
        self.assertEqual([event["actor_id"] for event in events], ["owner-a", "reviewer", "admin"])
        self.assertEqual(
            reopened.audit(owner_id="owner-b", agent_id="research", version="1.2.0"),
            (),
        )
        self.assertEqual(reopened.get(agent_id="research", version="1.2.0")["state"], "revoked")

    def test_manifest_revocation_requires_approved_state_and_exact_digest(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        with self.assertRaises(AgentManifestConflict):
            self.store.revoke(
                reviewer_id="admin", agent_id="research", version="1.2.0",
                expected_digest=submitted["digest"], now=self.now,
            )
        self.store.review(
            reviewer_id="reviewer", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        with self.assertRaises(AgentManifestConflict):
            self.store.revoke(
                reviewer_id="admin", agent_id="research", version="1.2.0",
                expected_digest="0" * 64, now=self.now,
            )

    def test_manifest_versions_are_separate_and_immutable(self):
        first = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        second_manifest = dict(self.manifest, version="1.3.0", name="Research specialist v2")
        second = self.store.submit(owner_id="owner-a", manifest=second_manifest, now=self.now)
        self.assertNotEqual(first["digest"], second["digest"])
        self.assertEqual(self.store.get(agent_id="research", version="1.2.0")["manifest"]["name"],
                         "Research specialist")


    def _tamper_manifest_name(self):
        altered = dict(self.manifest, name="Altered after submission")
        encoded = json.dumps(
            {
                "agent_id": altered["agent_id"],
                "name": altered["name"],
                "version": altered["version"],
                "capabilities": sorted(altered["capabilities"]),
                "action": altered["action"],
                "permissions": sorted(altered["permissions"]),
            },
            sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        )
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE agent_manifest_versions SET manifest_json=? "
                "WHERE agent_id=? AND version=?",
                (encoded, "research", "1.2.0"),
            )

    def test_read_paths_reject_manifest_bytes_that_do_not_match_digest(self):
        self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        self._tamper_manifest_name()
        with self.assertRaises(AgentManifestIntegrityError):
            self.store.get(agent_id="research", version="1.2.0")
        with self.assertRaises(AgentManifestIntegrityError):
            self.store.list(owner_id="owner-a")

    def test_review_rejects_tampered_manifest_before_approval(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        self._tamper_manifest_name()
        with self.assertRaises(AgentManifestIntegrityError):
            self.store.review(
                reviewer_id="reviewer", agent_id="research", version="1.2.0",
                expected_digest=submitted["digest"], approve=True, now=self.now,
            )

    def test_revoke_rejects_tampered_manifest_before_revocation(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        self.store.review(
            reviewer_id="reviewer", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        self._tamper_manifest_name()
        with self.assertRaises(AgentManifestIntegrityError):
            self.store.revoke(
                reviewer_id="admin", agent_id="research", version="1.2.0",
                expected_digest=submitted["digest"], now=self.now,
            )


if __name__ == "__main__":
    unittest.main()
