import tempfile
import unittest
from pathlib import Path

from core.coding_tasks import (
    CodingTaskConflict, CodingTaskError, CodingTaskStore, CodingTaskTransitionError,
)


class CodingTaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = CodingTaskStore(str(Path(self.tmp.name) / "coding.sqlite3"))

    def create(self, key="task-1"):
        return self.store.create(idempotency_key=key, goal="Fix the bug", workspace=str(Path(self.tmp.name)), base_commit_sha="a" * 40)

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

    def test_reopening_store_does_not_rewrite_current_schema(self):
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            before = db.execute("PRAGMA schema_version").fetchone()[0]
        CodingTaskStore(self.store.database_path)
        with sqlite3.connect(self.store.database_path) as db:
            after = db.execute("PRAGMA schema_version").fetchone()[0]
        self.assertEqual(after, before)

    def test_idempotency_key_payload_mismatch_fails(self):
        self.create()
        with self.assertRaises(CodingTaskConflict):
            self.store.create(idempotency_key="task-1", goal="Different goal", workspace=str(Path(self.tmp.name)))

    def test_sql_cannot_change_patch_while_awaiting_review(self):
        task = self.create()
        task = self.store.attach_patch(task.task_id, expected_version=task.version,
                                       patch="diff --git a/a b/a\\n")
        task = self.store.transition(task.task_id, expected_version=task.version, new_state="ready_for_review")
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE coding_tasks SET patch=? WHERE task_id=?",
                           ("diff --git a/evil b/evil\\n", task.task_id))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE coding_tasks SET base_commit_sha=? WHERE task_id=?",
                           ("b" * 40, task.task_id))
        self.assertEqual(self.store.get(task.task_id).patch, task.patch)

    def test_review_requires_patch_and_pinned_base(self):
        task = self.create()
        with self.assertRaises(CodingTaskTransitionError):
            self.store.transition(task.task_id, expected_version=task.version, new_state="ready_for_review")
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE coding_tasks SET state='ready_for_review' WHERE task_id=?",
                           (task.task_id,))

    def test_sql_cannot_insert_task_outside_draft(self):
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            for state in ("ready_for_review", "approved", "completed"):
                with self.subTest(state=state):
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute(
                            """INSERT INTO coding_tasks
                            (task_id, idempotency_key, goal, workspace, state, plan_json,
                             created_at, updated_at, version)
                            VALUES (?, ?, 'goal', '/tmp', ?, '[]', 'now', 'now', 0)""",
                            (f"forged-{state}", f"key-{state}", state),
                        )

    def test_sql_cannot_skip_review_state(self):
        task = self.create()
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    """UPDATE coding_tasks SET state='approved', review='review',
                       patch='diff --git a/a b/a', patch_sha256=?, version=version+1
                       WHERE task_id=?""",
                    ("a" * 64, task.task_id),
                )
        self.assertEqual(self.store.get(task.task_id).state, "draft")

    def test_approval_requires_base_commit_sha(self):
        task = self.store.create(idempotency_key="missing-base", goal="Fix", workspace=str(Path(self.tmp.name)))
        task = self.store.attach_patch(task.task_id, expected_version=task.version,
                                       patch="diff --git a/a b/a\\n")
        with self.assertRaises(CodingTaskTransitionError):
            self.store.transition(task.task_id, expected_version=task.version, new_state="ready_for_review")

    def test_review_rejects_malformed_pinned_commit_sha_in_application_layer(self):
        task = self.create()
        task = self.store.attach_patch(task.task_id, expected_version=task.version,
                                       patch="diff --git a/a b/a\\n")
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            db.execute("UPDATE coding_tasks SET base_commit_sha=? WHERE task_id=?",
                       ("not-a-commit", task.task_id))
        with self.assertRaises(CodingTaskTransitionError):
            self.store.transition(task.task_id, expected_version=task.version, new_state="ready_for_review")
        self.assertEqual(self.store.get(task.task_id).state, "draft")
    def test_approval_requires_nonempty_review_in_application_layer(self):
        task = self.create()
        task = self.store.attach_patch(task.task_id, expected_version=task.version,
                                       patch="diff --git a/a b/a\\n")
        task = self.store.transition(task.task_id, expected_version=task.version, new_state="ready_for_review")
        with self.assertRaises(CodingTaskTransitionError):
            self.store.transition(task.task_id, expected_version=task.version, new_state="approved")
        with self.assertRaises(ValueError):
            self.store.transition(task.task_id, expected_version=task.version, new_state="approved", review="   ")
        self.assertEqual(self.store.get(task.task_id).state, "ready_for_review")
    def test_transition_rejects_invalid_expected_version_types(self):
        task = self.create()
        for invalid in (True, -1, 0.5, "0"):
            with self.subTest(expected_version=invalid):
                with self.assertRaises(ValueError):
                    self.store.transition(task.task_id, expected_version=invalid, new_state="cancelled")
        self.assertEqual(self.store.get(task.task_id).state, "draft")

    def test_transition_rejects_non_string_state(self):
        task = self.create()
        with self.assertRaises(ValueError):
            self.store.transition(task.task_id, expected_version=task.version, new_state=[])
        self.assertEqual(self.store.get(task.task_id).state, "draft")

    def test_attach_patch_rejects_invalid_expected_version_types(self):
        task = self.create()
        patch = "diff --git a/a.py b/a.py\\n"
        for invalid in (True, -1, 0.5, "0"):
            with self.subTest(expected_version=invalid):
                with self.assertRaises(ValueError):
                    self.store.attach_patch(task.task_id, expected_version=invalid, patch=patch)
        self.assertIsNone(self.store.get(task.task_id).patch)
        self.assertEqual(self.store.get(task.task_id).version, 0)

    def test_create_idempotency_key_reuses_existing_record(self):
        first = self.create(key="same-idempotency-key")
        second = self.store.create(
            idempotency_key="same-idempotency-key",
            goal=first.goal, workspace=first.workspace,
            base_commit_sha=first.base_commit_sha,
        )
        self.assertEqual(second.task_id, first.task_id)
        self.assertEqual(second.version, first.version)

    def test_create_idempotency_key_rejects_different_payload(self):
        first = self.create(key="same-key-different-payload")
        with self.assertRaises(CodingTaskConflict):
            self.store.create(
                idempotency_key="same-key-different-payload",
                goal="different goal", workspace=first.workspace,
                base_commit_sha=first.base_commit_sha,
            )

    def test_mutations_reject_invalid_task_identifiers(self):
        task = self.create()
        invalid_ids = (None, [], "", "x" * 201, "bad\x00id")
        for invalid_id in invalid_ids:
            with self.subTest(task_id=invalid_id):
                with self.assertRaises(ValueError):
                    self.store.update_plan(
                        invalid_id, expected_version=task.version,
                        plan=[{"title": "Inspect", "description": "Validate identifier"}],
                    )
                with self.assertRaises(ValueError):
                    self.store.delete(invalid_id, expected_version=task.version)
        self.assertEqual(self.store.get(task.task_id).state, "draft")
        self.assertEqual(self.store.get(task.task_id).version, 0)

    def test_text_fields_reject_unpaired_unicode_surrogates(self):
        with self.assertRaises(ValueError):
            self.store.create(
                idempotency_key="surrogate-key",
                goal="invalid \ud800 text",
                workspace=str(Path(self.tmp.name)),
            )
        task = self.create()
        with self.assertRaises(ValueError):
            self.store.update_plan(
                task.task_id, expected_version=task.version,
                plan=[{"title": "invalid \ud800", "description": "description"}],
            )
        self.assertEqual(self.store.get(task.task_id).version, 0)
        with self.assertRaises(ValueError):
            self.store.attach_patch(
                task.task_id, expected_version=task.version,
                patch="diff --git a/file b/file\n+\ud800",
            )
        self.assertIsNone(self.store.get(task.task_id).patch)

    def test_record_rejects_duplicate_keys_in_persisted_plan(self):
        import sqlite3

        task = self.create(key="duplicate-plan-json-keys")
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE coding_tasks SET plan_json=? WHERE task_id=?",
                ('[{"title":"first","title":"second","description":"valid"}]', task.task_id),
            )
        with self.assertRaises(CodingTaskError):
            self.store.get(task.task_id)

    def test_corrupt_persisted_plan_fails_closed(self):
        import sqlite3
        task = self.create()
        corrupt_values = ("not-json", "{}", '[{"title":"missing description"}]', '[{"title":7,"description":"bad"}]')
        for index, value in enumerate(corrupt_values):
            with self.subTest(plan_json=value):
                with sqlite3.connect(self.store.database_path) as db:
                    db.execute("UPDATE coding_tasks SET plan_json=? WHERE task_id=?", (value, task.task_id))
                with self.assertRaises(CodingTaskError):
                    self.store.get(task.task_id)
                with sqlite3.connect(self.store.database_path) as db:
                    db.execute("UPDATE coding_tasks SET plan_json='[]' WHERE task_id=?", (task.task_id,))
    def test_plan_is_bounded_and_versioned(self):
        task = self.create()
        task = self.store.update_plan(task.task_id, expected_version=task.version,
                                     plan=[{"title": "Inspect", "description": "Read code and tests"}])
        self.assertEqual(task.version, 1)
        self.assertEqual(task.plan[0]["title"], "Inspect")
        with self.assertRaises(CodingTaskConflict):
            self.store.update_plan(task.task_id, expected_version=0, plan=[])

    def test_patch_integrity_predicate_returns_false_for_corrupt_record(self):
        task = self.create(key="patch-integrity-corrupt-record")
        task = self.store.attach_patch(
            task.task_id, expected_version=task.version, patch="diff --git a/a b/a\\n",
        )
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE coding_tasks SET patch_sha256=? WHERE task_id=?",
                ("0" * 64, task.task_id),
            )
        self.assertFalse(self.store.patch_integrity_ok(task.task_id))
        with self.assertRaises(CodingTaskError):
            self.store.get(task.task_id)

    def test_approval_rejects_patch_digest_tampered_before_review(self):
        task = self.create()
        patch = "diff --git a/a.py b/a.py\\n--- a/a.py\\n+++ b/a.py\\n"
        task = self.store.attach_patch(task.task_id, expected_version=task.version, patch=patch)
        task = self.store.transition(task.task_id, expected_version=task.version, new_state="ready_for_review")
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            db.execute("UPDATE coding_tasks SET patch_sha256=? WHERE task_id=?",
                       ("0" * 64, task.task_id))
        with self.assertRaises(CodingTaskError):
            self.store.get(task.task_id)
        with self.assertRaises(CodingTaskTransitionError):
            self.store.transition(task.task_id, expected_version=task.version, new_state="approved",
                                  review="Reviewed tampered metadata.")

    def test_delete_rejects_approved_task_with_domain_error(self):
        task = self.create(key="delete-approved-task")
        task = self.store.attach_patch(
            task.task_id, expected_version=task.version,
            patch="diff --git a/a b/a\\n",
        )
        task = self.store.transition(
            task.task_id, expected_version=task.version, new_state="ready_for_review",
        )
        task = self.store.transition(
            task.task_id, expected_version=task.version, new_state="approved",
            review="Reviewed and approved.",
        )
        with self.assertRaises(CodingTaskTransitionError):
            self.store.delete(task.task_id, expected_version=task.version)
        self.assertEqual(self.store.get(task.task_id).state, "approved")

    def test_mutate_enforces_state_machine_before_sqlite(self):
        task = self.create(key="mutate-state-machine")
        with self.assertRaises(CodingTaskTransitionError):
            self.store._mutate(
                task.task_id, task.version, "draft", "approved",
                {"review": "Bypassed review state"},
            )
        with self.assertRaises(CodingTaskTransitionError):
            self.store._mutate(
                task.task_id, task.version, "draft", "completed", {},
            )
        self.assertEqual(self.store.get(task.task_id).state, "draft")
        self.assertEqual(self.store.get(task.task_id).version, task.version)

    def test_mutate_rejects_caller_controlled_metadata_columns(self):
        task = self.create(key="mutate-controlled-columns")
        for field, value in (("state", "cancelled"), ("version", 999), ("updated_at", "2000-01-01T00:00:00+00:00")):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.store._mutate(
                        task.task_id, task.version, "draft", "draft",
                        {field: value},
                    )
        self.assertEqual(self.store.get(task.task_id).state, "draft")
        self.assertEqual(self.store.get(task.task_id).version, task.version)

    def test_mutate_rejects_invalid_internal_state_and_updates(self):
        task = self.create(key="mutate-invalid-inputs")
        with self.assertRaises(ValueError):
            self.store._mutate(task.task_id, task.version, "unknown", "draft", {})
        with self.assertRaises(ValueError):
            self.store._mutate(task.task_id, task.version, "draft", "unknown", {})
        with self.assertRaises(ValueError):
            self.store._mutate(task.task_id, task.version, "draft", "draft", None)
        with self.assertRaises(ValueError):
            self.store._mutate(task.task_id, task.version, "draft", "draft", {1: "invalid"})

    def test_completion_rejects_invalid_unicode_run_id(self):
        task = self.create(key="invalid-completion-run-id")
        with self.assertRaises(ValueError):
            self.store.complete_with_execution_evidence(
                task.task_id, expected_version=task.version,
                run_id="\ud800", evidence_store=object(),
            )

    def test_record_rejects_state_invariant_corruption(self):
        import sqlite3

        task = self.create(key="corrupt-state-invariant")
        with sqlite3.connect(self.store.database_path) as db:
            db.execute("DROP TRIGGER coding_tasks_enforce_state_machine")
            db.execute("UPDATE coding_tasks SET state='approved' WHERE task_id=?", (task.task_id,))
        with self.assertRaises(CodingTaskError):
            self.store.get(task.task_id)

    def test_record_rejects_update_timestamp_before_creation(self):
        import sqlite3

        task = self.create(key="corrupt-timestamp-order")
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE coding_tasks SET updated_at='2000-01-01T00:00:00+00:00' WHERE task_id=?",
                (task.task_id,),
            )
        with self.assertRaises(CodingTaskError):
            self.store.get(task.task_id)

    def test_record_rejects_corrupt_task_metadata(self):
        import sqlite3

        cases = (
            ("state", "unknown"),
            ("version", -1),
            ("base_commit_sha", "not-a-commit"),
            ("created_at", "not-a-timestamp"),
            ("goal", ""),
        )
        for index, (column, value) in enumerate(cases):
            task = self.create(key=f"corrupt-metadata-{index}")
            with sqlite3.connect(self.store.database_path) as db:
                db.execute(f"UPDATE coding_tasks SET {column}=? WHERE task_id=?", (value, task.task_id))
            with self.assertRaises(CodingTaskError):
                self.store.get(task.task_id)

    def test_record_rejects_surrogate_in_persisted_plan(self):
        import sqlite3

        task = self.create()
        with sqlite3.connect(self.store.database_path) as db:
            db.execute(
                "UPDATE coding_tasks SET plan_json=? WHERE task_id=?",
                ('[{"title":"\\ud800","description":"valid"}]', task.task_id),
            )
        with self.assertRaises(CodingTaskError):
            self.store.get(task.task_id)

    def test_record_rejects_malformed_persisted_patch_metadata(self):
        import sqlite3

        task = self.create()
        patch = "diff --git a/a.py b/a.py\\n--- a/a.py\\n+++ b/a.py\\n"
        task = self.store.attach_patch(task.task_id, expected_version=task.version, patch=patch)
        with sqlite3.connect(self.store.database_path) as db:
            db.execute("UPDATE coding_tasks SET patch_sha256=NULL WHERE task_id=?", (task.task_id,))
        with self.assertRaises(CodingTaskError):
            self.store.get(task.task_id)

        task = self.create()
        with sqlite3.connect(self.store.database_path) as db:
            db.execute("UPDATE coding_tasks SET patch=?, patch_sha256=? WHERE task_id=?",
                       ("not a diff", "0" * 64, task.task_id))
        with self.assertRaises(CodingTaskError):
            self.store.get(task.task_id)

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
        # Approval freezes the exact patch and workspace even for direct SQL callers.
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE coding_tasks SET patch='tampered' WHERE task_id=?", (task.task_id,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE coding_tasks SET workspace='/tmp/attacker' WHERE task_id=?", (task.task_id,))
        self.assertEqual(self.store.get(task.task_id).patch, task.patch)
        # A caller bypassing the Python state machine still cannot mark a task
        # complete through direct SQL while the trusted execution pipeline is disabled.
        import sqlite3
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE coding_tasks SET state='completed' WHERE task_id=?", (task.task_id,))
        self.assertEqual(self.store.get(task.task_id).state, "approved")
        with sqlite3.connect(self.store.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM coding_tasks WHERE task_id=?", (task.task_id,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    """INSERT INTO coding_tasks
                    (task_id, idempotency_key, goal, workspace, state, plan_json, patch,
                     patch_sha256, review, created_at, updated_at, version)
                    VALUES ('forged-approved', 'forged-key', 'goal', '/tmp', 'approved',
                            '[]', NULL, NULL, 'review', 'now', 'now', 0)"""
                )
        self.assertEqual(self.store.get(task.task_id).state, "approved")
        with self.assertRaises(CodingTaskTransitionError):
            self.store.transition(task.task_id, expected_version=task.version, new_state="completed",
                                  review="Attempted direct completion.")
        with self.assertRaises(CodingTaskTransitionError):
            self.store._mutate(task.task_id, task.version, "approved", "completed", {})
        from core.coding_task_execution import (
            CodingTaskExecutionEvidence, CodingTaskExecutionStore,
        )
        evidence_store = CodingTaskExecutionStore(str(Path(self.tmp.name) / "execution.sqlite3"))
        with self.assertRaises(CodingTaskTransitionError):
            self.store.complete_with_execution_evidence(
                task.task_id, expected_version=task.version, run_id="missing-run",
                evidence_store=evidence_store,
            )
        failed = CodingTaskExecutionEvidence(
            run_id="run-failed-1", task_id=task.task_id, patch_sha256=task.patch_sha256,
            command_sha256="a" * 64, output_sha256="b" * 64, output_bytes=10,
            returncode=1, timed_out=False, output_truncated=False,
            duration_seconds=0.1, created_at="2026-11-30T00:00:00+00:00",
        )
        evidence_store.record(failed)
        with self.assertRaises(CodingTaskTransitionError):
            self.store.complete_with_execution_evidence(
                task.task_id, expected_version=task.version, run_id=failed.run_id,
                evidence_store=evidence_store,
            )
        evidence = CodingTaskExecutionEvidence(
            run_id="run-success-1", task_id=task.task_id, patch_sha256=task.patch_sha256,
            command_sha256="a" * 64, output_sha256="b" * 64, output_bytes=10,
            returncode=0, timed_out=False, output_truncated=False,
            duration_seconds=0.1, created_at="2026-11-30T00:00:00+00:00",
        )
        evidence_store.record(evidence)
        with self.assertRaises(CodingTaskTransitionError):
            self.store.complete_with_execution_evidence(
                task.task_id, expected_version=task.version, run_id=evidence.run_id,
                evidence_store=evidence_store,
            )
        self.assertEqual(self.store.get(task.task_id).state, "approved")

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
        for invalid_states in (("unknown",), ([],), None, "draft"):
            with self.subTest(states=invalid_states):
                with self.assertRaises(ValueError):
                    self.store.list_tasks(states=invalid_states)


if __name__ == "__main__":
    unittest.main()
