import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from core.coding_task_execution import CodingTaskExecutionError, CodingTaskExecutionStore, execute_approved_coding_task
from core.coding_task_runner import SandboxExecutionRequest, SandboxExecutionResult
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
            task_id=self.task.task_id, execution_key="coding-attempt-0001",
            image="python:3.12", workspace=str(self.workspace),
            command=["pytest","-q"], approve=lambda task_id, patch_hash, request: True)
        args.update(overrides); return execute_approved_coding_task(**args)
    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_persists_hash_only_evidence(self, run):
        run.return_value = SandboxExecutionResult(0,"tests passed\n",False,False,0.2)
        result,evidence = self.call(); saved = self.evidence.get(evidence.run_id)
        self.assertEqual(result.returncode,0); self.assertEqual(saved.output_sha256,evidence.output_sha256)
        self.assertFalse(hasattr(saved,"output"))
        request = SandboxExecutionRequest("python:3.12",str(self.workspace.resolve()),("pytest","-q"),30,512,1000,1048576)
        self.assertTrue(run.call_args.kwargs["approve"](request))
    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_approval_binds_task_and_patch(self, run):
        run.return_value = SandboxExecutionResult(0,"ok",False,False,0.1); seen=[]
        self.call(approve=lambda tid,digest,req: seen.append((tid,digest,req)) or True)
        request = SandboxExecutionRequest("python:3.12",str(self.workspace.resolve()),("pytest","-q"),30,512,1000,1048576)
        self.assertTrue(run.call_args.kwargs["approve"](request))
        self.assertEqual(seen[0][0],self.task.task_id); self.assertEqual(seen[0][1],self.task.patch_sha256)
        self.assertIsInstance(seen[0][2],SandboxExecutionRequest)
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

    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_execution_key_is_single_use_before_runner_invocation(self, run):
        run.return_value = SandboxExecutionResult(0, "ok", False, False, 0.1)
        self.call()
        with self.assertRaisesRegex(CodingTaskExecutionError, "already used"):
            self.call()
        self.assertEqual(run.call_count, 1)

    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_execution_key_rejects_nul_before_runner_invocation(self, run):
        with self.assertRaisesRegex(CodingTaskExecutionError, "execution_key"):
            self.call(execution_key="coding-attempt-\x00-01")
        run.assert_not_called()

    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_runner_exception_leaves_non_replayable_uncertain_attempt(self, run):
        run.side_effect = RuntimeError("runner exited after process launch")
        with self.assertRaisesRegex(CodingTaskExecutionError, "outcome is uncertain"):
            self.call()
        with self.assertRaisesRegex(CodingTaskExecutionError, "already used"):
            self.call()
        self.assertEqual(run.call_count, 1)

    def test_execution_attempts_are_owner_scoped_and_legacy_attempts_excluded(self):
        alice_hash = CodingTaskStore.owner_digest("alice")
        bob_hash = CodingTaskStore.owner_digest("bob")
        alice = self.evidence.reserve_attempt(execution_key="alice-exec-0001", task_id="task-alice",
            patch_sha256="a" * 64, command_sha256="b" * 64, owner_hash=alice_hash)
        bob = self.evidence.reserve_attempt(execution_key="bob-exec-0001", task_id="task-bob",
            patch_sha256="c" * 64, command_sha256="d" * 64, owner_hash=bob_hash)
        legacy = self.evidence.reserve_attempt(execution_key="legacy-exec-01", task_id="task-legacy",
            patch_sha256="e" * 64, command_sha256="f" * 64)
        self.assertEqual([item.attempt_id for item in self.evidence.list_attempts_for_owner(owner_hash=alice_hash)], [alice])
        self.assertEqual([item.attempt_id for item in self.evidence.list_attempts_for_owner(owner_hash=bob_hash)], [bob])
        self.assertEqual(self.evidence.get_attempt_for_owner(alice, owner_hash=alice_hash).attempt_id, alice)
        with self.assertRaises(KeyError):
            self.evidence.get_attempt_for_owner(alice, owner_hash=bob_hash)
        with self.assertRaises(KeyError):
            self.evidence.get_attempt_for_owner(legacy, owner_hash=alice_hash)

    def test_owner_hash_validation_rejects_untrusted_values(self):
        with self.assertRaises(CodingTaskExecutionError):
            self.evidence.reserve_attempt(execution_key="bad-owner-0001", task_id="task",
                patch_sha256="a" * 64, command_sha256="b" * 64, owner_hash="alice")

if __name__ == "__main__": unittest.main()
