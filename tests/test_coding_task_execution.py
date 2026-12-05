import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.coding_task_execution import (
    CodingTaskExecutionError,
    CodingTaskExecutionStore,
    execute_approved_coding_task,
)
from core.coding_tasks import CodingTaskStore
from core.sandbox_policy import SandboxPolicy


class CodingTaskExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.tasks = CodingTaskStore(str(root / "tasks.sqlite3"))
        self.evidence = CodingTaskExecutionStore(str(root / "evidence.sqlite3"))
        task = self.tasks.create(
            idempotency_key="task-1", goal="Fix bug", workspace=str(self.workspace)
        )
        task = self.tasks.attach_patch(
            task.task_id,
            expected_version=task.version,
            patch=(
                "diff --git a/a.py b/a.py\n"
                "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n"
            ),
        )
        task = self.tasks.transition(
            task.task_id, expected_version=task.version, new_state="ready_for_review"
        )
        self.task = self.tasks.transition(
            task.task_id,
            expected_version=task.version,
            new_state="approved",
            review="Human reviewed patch.",
        )

    def call(self, **overrides):
        args = dict(
            task_store=self.tasks,
            evidence_store=self.evidence,
            policy=SandboxPolicy(),
            task_id=self.task.task_id,
            image="python@sha256:" + "a" * 64,
            workspace=str(self.workspace),
            command=["pytest", "-q"],
            approve=lambda *_: self.fail("legacy approval callback must not run"),
        )
        args.update(overrides)
        return execute_approved_coding_task(**args)

    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_legacy_entrypoint_fails_closed_even_if_runner_is_mocked(self, runner):
        with self.assertRaisesRegex(
            CodingTaskExecutionError,
            "legacy coding-task execution is disabled",
        ):
            self.call()
        runner.assert_not_called()

    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_legacy_entrypoint_never_invokes_approval_or_persists_evidence(self, runner):
        approved = []
        with self.assertRaises(CodingTaskExecutionError):
            self.call(approve=lambda *args: approved.append(args) or True)
        runner.assert_not_called()
        self.assertEqual(approved, [])
        with self.assertRaises(KeyError):
            self.evidence.get("nonexistent-run")

    @patch("core.coding_task_execution.run_sandboxed_task")
    def test_unapproved_task_still_fails_closed(self, runner):
        self.tasks.transition(
            self.task.task_id,
            expected_version=self.task.version,
            new_state="cancelled",
        )
        with self.assertRaisesRegex(CodingTaskExecutionError, "legacy coding-task execution is disabled"):
            self.call()
        runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
