from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hackback.sandbox import DockerSandbox, SandboxError


_CONTAINER_ID = "a" * 64


class DockerSandboxOrphanCleanupTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = DockerSandbox(
            "/tmp/yuki-sandbox-test",
            allowed_images=("registry.example/yuki@sha256:" + "b" * 64,),
            enabled=True,
            approver=lambda _description: True,
            docker_binary="/usr/bin/docker",
        )

    @patch("hackback.sandbox.subprocess.run")
    def test_cleanup_only_removes_containers_with_exact_task_labels(self, run):
        run.side_effect = [
            SimpleNamespace(returncode=0, stdout=_CONTAINER_ID + "\n"),
            SimpleNamespace(returncode=0, stdout=""),
        ]
        self.assertEqual(self.sandbox.cleanup_task_containers("task-1"), 1)
        query = run.call_args_list[0].args[0]
        self.assertEqual(query[:4], [
            "/usr/bin/docker", "ps", "-aq", "--no-trunc",
        ])
        self.assertIn("label=yuki.execution=true", query)
        self.assertIn("label=yuki.task_id=task-1", query)
        self.assertEqual(run.call_args_list[1].args[0], [
            "/usr/bin/docker", "rm", "--force", _CONTAINER_ID,
        ])
        for call in run.call_args_list:
            self.assertFalse(call.kwargs["shell"])
            self.assertIsNotNone(call.kwargs["timeout"])

    @patch("hackback.sandbox.subprocess.run")
    def test_cleanup_rejects_malformed_container_ids(self, run):
        run.return_value = SimpleNamespace(returncode=0, stdout="not-a-container-id\n")
        with self.assertRaises(SandboxError):
            self.sandbox.cleanup_task_containers("task-1")
        self.assertEqual(run.call_count, 1)

    @patch("hackback.sandbox.subprocess.run")
    def test_cleanup_fails_closed_when_docker_query_fails(self, run):
        run.return_value = SimpleNamespace(returncode=1, stdout="")
        with self.assertRaises(SandboxError):
            self.sandbox.cleanup_task_containers("task-1")

    def test_cleanup_rejects_invalid_task_identifier_before_docker_call(self):
        with patch("hackback.sandbox.subprocess.run") as run:
            with self.assertRaises(SandboxError):
                self.sandbox.cleanup_task_containers("../other-task")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
