import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from core.coding_task_execution import CodingTaskExecutionError, CodingTaskExecutionStore, execute_approved_coding_task
from core.coding_tasks import CodingTaskStore
from core.sandbox_policy import SandboxPolicy

class CodingTaskExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name); self.workspace = root / "workspace"; self.workspace.mkdir()
        self.tasks = CodingTaskStore(str(root / "tasks.sqlite3"))
        self.evidence = CodingTaskExecutionStore(str(root / "evidence.sqlite3"))
        task = self.tasks.create(idempotency_key="task-1", goal="Fix bug", workspace=str(self.workspace))
        task = self.tasks.attach_patch(task.task_id, expected_version=task.version,
            patch="diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n")
        task = self.tasks.transition(task.task_id, expected_version=task.version, new_state="ready_for_review")
        self.task = self.tasks.transition(task.task_id, expected_version=task.version, new_state="approved",
                                          review="Human reviewed patch.")
    def call(self, **overrides):
        args = dict(task_store=self.tasks, evidence_store=self.evidence, policy=SandboxPolicy(),
            task_id=self.task.task_id, image="python:3.12", workspace=str(self.workspace),
            command=["pytest","-q"], approve=lambda task_id, patch_hash, request: True)
        args.update(overrides); return execute_approved_coding_task(**args)
    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_execution_fails_closed_until_patch_staging_exists(self, run):
        with self.assertRaisesRegex(CodingTaskExecutionError, "reviewed patch staging"):
            self.call()
        run.assert_not_called()
        self.assertEqual(self.evidence.get if False else self.tasks.get(self.task.task_id).state, "approved")

    def test_evidence_rejects_malformed_records_and_is_append_only(self):
        import sqlite3
        from dataclasses import replace
        from core.coding_task_execution import CodingTaskExecutionEvidence
        valid = CodingTaskExecutionEvidence(
            "run-immutable", self.task.task_id, self.task.patch_sha256,
            "a" * 64, "b" * 64, 0, 0, False, False, 0.0,
            "2026-11-30T00:00:00+00:00",
        )
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, patch_sha256="not-a-digest"))
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, output_bytes=-1))
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, created_at="2026-11-30T00:00:00"))
        self.evidence.record(valid)
        with sqlite3.connect(self.evidence.database_path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE coding_task_execution_evidence SET returncode=1 WHERE run_id=?",
                           (valid.run_id,))
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("DELETE FROM coding_task_execution_evidence WHERE run_id=?",
                           (valid.run_id,))

    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_execution_never_invokes_runner_before_patch_staging(self, run):
        with self.assertRaisesRegex(CodingTaskExecutionError, "reviewed patch staging"):
            self.call(approve=lambda *_: self.fail("approval must not be requested"))
        run.assert_not_called()

    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_unapproved_task_denied(self, run):
        self.tasks.transition(self.task.task_id,expected_version=self.task.version,new_state="cancelled")
        with self.assertRaises(CodingTaskExecutionError): self.call()
        run.assert_not_called()
    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_workspace_mismatch_denied(self, run):
        with self.assertRaises(CodingTaskExecutionError): self.call(workspace=str(Path(self.tmp.name)))
        run.assert_not_called()
    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_command_allowlist(self, run):
        with self.assertRaises(CodingTaskExecutionError): self.call(command=["sh","-c","echo unsafe"])
        run.assert_not_called()
    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_tampered_patch_denied(self, run):
        with patch.object(self.tasks,"patch_integrity_ok",return_value=False):
            with self.assertRaises(CodingTaskExecutionError): self.call()
        run.assert_not_called()
if __name__ == "__main__": unittest.main()
