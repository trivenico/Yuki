import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from automation.agent_catalog import AgentManifestConflict, AgentManifestStore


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

    def test_catalog_rejects_naive_timestamps(self):
        with self.assertRaisesRegex(ValueError, "timezone_aware"):
            self.store.submit(
                owner_id="owner-a", manifest=self.manifest,
                now=datetime(2026, 12, 7),
            )

    def test_persisted_manifest_digest_and_json_are_verified_on_read(self):
        from contextlib import closing
        import sqlite3

        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        with closing(sqlite3.connect(self.store.database_path)) as db, db:
            db.execute(
                "UPDATE agent_manifest_versions SET manifest_json=? WHERE agent_id=? AND version=?",
                ('{"agent_id":"research","agent_id":"attacker","name":"Research specialist",'
                 '"version":"1.2.0","capabilities":["research"],"action":"emit","permissions":[]}',
                 "research", "1.2.0"),
            )
        with self.assertRaisesRegex(ValueError, "manifest_record_corrupt"):
            self.store.get(agent_id="research", version="1.2.0")

        self.store = AgentManifestStore(str(Path(self.tmp.name) / "catalog-clean.sqlite3"))
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        with closing(sqlite3.connect(self.store.database_path)) as db, db:
            db.execute(
                "UPDATE agent_manifest_versions SET digest=? WHERE agent_id=? AND version=?",
                ("0" * 64, "research", "1.2.0"),
            )
        with self.assertRaisesRegex(ValueError, "manifest_record_corrupt"):
            self.store.list()

    def test_persisted_manifest_rejects_non_finite_and_tampered_state(self):
        from contextlib import closing
        import sqlite3

        self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        with closing(sqlite3.connect(self.store.database_path)) as db, db:
            db.execute(
                "UPDATE agent_manifest_versions SET manifest_json=? WHERE agent_id=? AND version=?",
                ('{"agent_id":"research","name":"Research specialist","version":"1.2.0",'
                 '"capabilities":["research"],"action":"emit","permissions":[],"extra":NaN}',
                 "research", "1.2.0"),
            )
        with self.assertRaisesRegex(ValueError, "manifest_record_corrupt"):
            self.store.get(agent_id="research", version="1.2.0")

    def test_review_rejects_naive_timestamps(self):
        submitted = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        with self.assertRaisesRegex(ValueError, "timezone_aware"):
            self.store.review(
                reviewer_id="reviewer", agent_id="research", version="1.2.0",
                expected_digest=submitted["digest"], approve=True,
                now=datetime(2026, 12, 7),
            )

    def test_catalog_writes_commit_and_audit_survives_reopen(self):
        reopened = AgentManifestStore(self.store.database_path)
        submitted = self.store.submit(
            owner_id="owner-a", manifest=self.manifest, now=self.now,
        )
        self.assertEqual(
            reopened.get(agent_id="research", version="1.2.0")["digest"],
            submitted["digest"],
        )
        approved = reopened.review(
            reviewer_id="reviewer", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], approve=True, now=self.now,
        )
        self.assertEqual(approved["state"], "approved")
        revoked = self.store.revoke(
            reviewer_id="reviewer", agent_id="research", version="1.2.0",
            expected_digest=submitted["digest"], now=self.now,
        )
        self.assertEqual(revoked["state"], "revoked")
        events = reopened.audit(agent_id="research", version="1.2.0")
        self.assertEqual(
            [event["action"] for event in events],
            ["submitted", "approved", "revoked"],
        )
        self.assertEqual(
            [event["actor_id"] for event in events],
            ["owner-a", "reviewer", "reviewer"],
        )

    def test_submission_rolls_back_when_audit_write_fails(self):
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(self.store.database_path)) as db, db:
            db.execute("""
                CREATE TRIGGER reject_manifest_audit
                BEFORE INSERT ON agent_manifest_audit
                BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        self.assertIsNone(self.store.get(agent_id="research", version="1.2.0"))

    def test_manifest_versions_are_separate_and_immutable(self):
        first = self.store.submit(owner_id="owner-a", manifest=self.manifest, now=self.now)
        second_manifest = dict(self.manifest, version="1.3.0", name="Research specialist v2")
        second = self.store.submit(owner_id="owner-a", manifest=second_manifest, now=self.now)
        self.assertNotEqual(first["digest"], second["digest"])
        self.assertEqual(self.store.get(agent_id="research", version="1.2.0")["manifest"]["name"],
                         "Research specialist")


if __name__ == "__main__":
    unittest.main()
