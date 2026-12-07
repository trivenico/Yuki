import tempfile
import unittest
from pathlib import Path

from core.coding_tasks import (
    CodingTaskConflict, CodingTaskStore, CodingTaskTransitionError,
)


class CodingTaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = CodingTaskStore(str(Path(self.tmp.name) / "coding.sqlite3"))

    def create(self, key="task-1"):
        return self.store.create(idempotency_key=key, goal="Fix the bug", workspace=str(Path(self.tmp.name)))

    def test_create_and_idempotent_retry(self):
        first = self.create()
        second = self.create()
        self.assertEqual(first.task_id, second.task_id)
        self.assertEqual(first.state, "draft")
        self.assertEqual(first.version, 0)

    def test_connections_are_closed_after_database_operations(self):
        task = self.create()
        # Windows refuses to remove a directory while SQLite handles are open.
        self.store.get(task.task_id)
        import os
        os.remove(Path(self.tmp.name) / "coding.sqlite3")
        self.assertFalse((Path(self.tmp.name) / "coding.sqlite3").exists())

    def test_idempotency_key_payload_mismatch_fails(self):
        self.create()
        with self.assertRaises(CodingTaskConflict):
            self.store.create(idempotency_key="task-1", goal="Different goal", workspace=str(Path(self.tmp.name)))

    def test_plan_is_bounded_and_versioned(self):
        task = self.create()
        task = self.store.update_plan(task.task_id, expected_version=task.version,
                                     plan=[{"title": "Inspect", "description": "Read code and tests"}])
        self.assertEqual(task.version, 1)
        self.assertEqual(task.plan[0]["title"], "Inspect")
        with self.assertRaises(CodingTaskConflict):
            self.store.update_plan(task.task_id, expected_version=0, plan=[])

    def test_patch_must_be_diff_and_integrity_is_checked(self):
        task = self.create()
        patch = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n"
        task = self.store.attach_patch(task.task_id, expected_version=task.version, patch=patch)
        self.assertTrue(self.store.patch_integrity_ok(task.task_id))
        with self.assertRaises(ValueError):
            self.store.attach_patch(task.task_id, expected_version=task.version, patch="not a diff")

    def test_review_lifecycle_requires_review_and_no_execution(self):
        task = self.create()
        task = self.store.update_plan(task.task_id, expected_version=task.version,
                                      plan=[{"title": "Test", "description": "Add regression test"}])
        task = self.store.attach_patch(task.task_id, expected_version=task.version,
                                       patch="diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n")
        task = self.store.transition(task.task_id, expected_version=task.version, new_state="ready_for_review")
        with self.assertRaises(CodingTaskTransitionError):
            self.store.transition(task.task_id, expected_version=task.version, new_state="completed")
        task = self.store.transition(task.task_id, expected_version=task.version, new_state="approved",
                                     review="Human inspected patch and test evidence.")
        self.assertEqual(task.state, "approved")
        task = self.store.transition(task.task_id, expected_version=task.version, new_state="completed",
                                     review="Merged separately after CI and human approval.")
        self.assertEqual(task.state, "completed")

    def test_invalid_plan_and_patch_bounds(self):
        task = self.create()
        with self.assertRaises(ValueError):
            self.store.update_plan(task.task_id, expected_version=task.version,
                                   plan=[{"title": "x", "description": "y", "run_shell": "rm -rf"}])
        with self.assertRaises(ValueError):
            self.store.attach_patch(task.task_id, expected_version=task.version, patch="x" * (256 * 1024 + 1))

    def test_invalid_limits_and_states(self):
        for value in (True, 0, 201, 1.5):
            with self.assertRaises(ValueError):
                self.store.list_tasks(limit=value)
        with self.assertRaises(ValueError):
            self.store.list_tasks(states=("unknown",))

    def test_owner_scoped_reads_isolate_users_and_exclude_legacy_rows(self):
        alice = self.store.create(idempotency_key="alice-key", goal="Alice task", workspace=str(Path(self.tmp.name)), owner_id="alice")
        bob = self.store.create(idempotency_key="bob-key", goal="Bob task", workspace=str(Path(self.tmp.name)), owner_id="bob")
        legacy = self.create("legacy-key")
        self.assertEqual([item.task_id for item in self.store.list_for_owner(owner_id="alice")], [alice.task_id])
        self.assertEqual([item.task_id for item in self.store.list_for_owner(owner_id="bob")], [bob.task_id])
        self.assertEqual(self.store.get_for_owner(alice.task_id, owner_id="alice").task_id, alice.task_id)
        with self.assertRaises(KeyError):
            self.store.get_for_owner(alice.task_id, owner_id="bob")
        with self.assertRaises(KeyError):
            self.store.get_for_owner(legacy.task_id, owner_id="alice")

    def test_owner_idempotency_reuse_cannot_cross_owners(self):
        self.store.create(idempotency_key="shared-key", goal="Same", workspace="/tmp", owner_id="alice")
        with self.assertRaises(CodingTaskConflict):
            self.store.create(idempotency_key="shared-key", goal="Same", workspace="/tmp", owner_id="bob")

    def test_owner_digest_is_not_raw_identity(self):
        task = self.store.create(idempotency_key="private-owner", goal="Private", workspace="/tmp", owner_id="alice")
        self.assertEqual(len(task.owner_hash), 64)
        self.assertNotEqual(task.owner_hash, "alice")

    def test_existing_database_migrates_legacy_rows_as_unowned(self):
        import sqlite3
        legacy_path = Path(self.tmp.name) / "legacy.sqlite3"
        with sqlite3.connect(legacy_path) as db:
            db.execute("""CREATE TABLE coding_tasks (
                task_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE,
                goal TEXT NOT NULL, workspace TEXT NOT NULL, state TEXT NOT NULL,
                plan_json TEXT NOT NULL, patch TEXT, patch_sha256 TEXT, review TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 0)""")
            db.execute("INSERT INTO coding_tasks VALUES ('legacy-task','legacy-key','Old task','/tmp','draft','[]',NULL,NULL,NULL,'2026-01-01','2026-01-01',0)")
        migrated = CodingTaskStore(str(legacy_path))
        self.assertIsNone(migrated.get("legacy-task").owner_hash)
        self.assertEqual(migrated.list_for_owner(owner_id="alice"), [])
        with self.assertRaises(KeyError):
            migrated.get_for_owner("legacy-task", owner_id="alice")


if __name__ == "__main__":
    unittest.main()
