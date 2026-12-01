import tempfile, unittest
from pathlib import Path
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
    def test_execution_fails_closed_until_patch_staging_exists(self):
        with self.assertRaisesRegex(CodingTaskExecutionError, "reviewed patch staging"):
            self.call()
        self.assertEqual(self.tasks.get(self.task.task_id).state, "approved")
        with __import__("sqlite3").connect(self.evidence.database_path) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM coding_task_execution_evidence").fetchone()[0],
                0,
            )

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

    def test_evidence_duration_rejects_overflow_and_non_finite_values(self):
        from dataclasses import replace
        from core.coding_task_execution import CodingTaskExecutionEvidence
        valid = CodingTaskExecutionEvidence(
            "run-duration", self.task.task_id, self.task.patch_sha256,
            "a" * 64, "b" * 64, 0, 0, False, False, 0.0,
            "2026-11-30T00:00:00+00:00",
        )
        for invalid in (10**10000, float("inf"), float("-inf"), float("nan"), -0.1, True):
            with self.subTest(duration=type(invalid).__name__):
                with self.assertRaises(ValueError):
                    self.evidence.record(replace(valid, duration_seconds=invalid))

    def test_evidence_integer_fields_must_fit_sqlite_integer_range(self):
        from dataclasses import replace
        from core.coding_task_execution import CodingTaskExecutionEvidence
        valid = CodingTaskExecutionEvidence(
            "run-integer-bounds", self.task.task_id, self.task.patch_sha256,
            "a" * 64, "b" * 64, 0, 0, False, False, 0.0,
            "2026-11-30T00:00:00+00:00",
        )
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, output_bytes=2**63))
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, returncode=2**63))
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, returncode=-(2**63)-1))

    def test_evidence_identifiers_must_be_canonical(self):
        from dataclasses import replace
        from core.coding_task_execution import CodingTaskExecutionEvidence
        valid = CodingTaskExecutionEvidence(
            "run-canonical", self.task.task_id, self.task.patch_sha256,
            "a" * 64, "b" * 64, 0, 0, False, False, 0.0,
            "2026-11-30T00:00:00+00:00",
        )
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, run_id=" run-canonical "))
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, task_id=" " + self.task.task_id))
        with self.assertRaises(ValueError):
            self.evidence.get(" run-canonical ")
        with self.assertRaises(ValueError):
            self.evidence.get("\ud800")

    def test_evidence_rejects_unpaired_surrogates(self):
        from dataclasses import replace
        from core.coding_task_execution import CodingTaskExecutionEvidence
        valid = CodingTaskExecutionEvidence(
            "run-surrogate", self.task.task_id, self.task.patch_sha256,
            "a" * 64, "b" * 64, 0, 0, False, False, 0.0,
            "2026-11-30T00:00:00+00:00",
        )
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, run_id="bad-\ud800"))
        with self.assertRaises(ValueError):
            self.evidence.record(replace(valid, created_at="bad-\ud800"))

    def test_evidence_get_rejects_corrupt_persisted_boolean_flags(self):
        import sqlite3
        from core.coding_task_execution import CodingTaskExecutionEvidence
        evidence = CodingTaskExecutionEvidence(
            "run-corrupt-flag", self.task.task_id, self.task.patch_sha256,
            "a" * 64, "b" * 64, 0, 0, False, False, 0.0,
            "2026-11-30T00:00:00+00:00",
        )
        self.evidence.record(evidence)
        with sqlite3.connect(self.evidence.database_path) as db:
            db.execute("DROP TRIGGER coding_execution_evidence_no_update")
            db.execute(
                "UPDATE coding_task_execution_evidence SET timed_out=2 WHERE run_id=?",
                (evidence.run_id,),
            )
        with self.assertRaises(CodingTaskExecutionError):
            self.evidence.get(evidence.run_id)

    def test_execution_never_invokes_runner_before_patch_staging(self):
        with self.assertRaisesRegex(CodingTaskExecutionError, "reviewed patch staging"):
            self.call(approve=lambda *_: self.fail("approval must not be requested"))

    def test_unapproved_task_denied(self):
        self.tasks.transition(self.task.task_id,expected_version=self.task.version,new_state="cancelled")
        with self.assertRaises(CodingTaskExecutionError): self.call()
    def test_workspace_mismatch_denied(self):
        with self.assertRaises(CodingTaskExecutionError): self.call(workspace=str(Path(self.tmp.name)))
    def test_command_allowlist(self):
        with self.assertRaises(CodingTaskExecutionError): self.call(command=["sh","-c","echo unsafe"])
    def test_tampered_patch_denied(self):
        self.tasks.patch_integrity_ok = lambda _task_id: False
        with self.assertRaises(CodingTaskExecutionError): self.call()
if __name__ == "__main__": unittest.main()
