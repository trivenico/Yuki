import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.coding_task_runner import SandboxExecutionError, run_sandboxed_task
from core.sandbox_policy import SandboxPolicy


class LegacyCodingTaskRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = str(Path(self.tmp.name))

    def test_legacy_runner_fails_closed_before_approval_or_docker(self):
        approve = unittest.mock.Mock(return_value=True)
        with (
            patch("core.coding_task_runner.build_docker_argv") as build,
            patch("core.coding_task_runner.subprocess.Popen") as popen,
        ):
            with self.assertRaisesRegex(
                SandboxExecutionError, "legacy Docker execution is disabled"
            ):
                run_sandboxed_task(
                    SandboxPolicy(),
                    image="python@sha256:" + "a" * 64,
                    workspace=self.workspace,
                    command=("python", "-V"),
                    approve=approve,
                )

        approve.assert_not_called()
        build.assert_not_called()
        popen.assert_not_called()

    def test_missing_approval_callback_is_rejected(self):
        with self.assertRaisesRegex(SandboxExecutionError, "approval callback"):
            run_sandboxed_task(
                SandboxPolicy(),
                image="python@sha256:" + "a" * 64,
                workspace=self.workspace,
                command=("python", "-V"),
                approve=None,
            )


if __name__ == "__main__":
    unittest.main()
