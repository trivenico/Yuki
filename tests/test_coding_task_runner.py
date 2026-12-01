import io
import os
import subprocess
import stat
import tempfile
import socket
from pathlib import Path
import unittest
from unittest.mock import patch

from core.coding_task_runner import SandboxExecutionError, SandboxExecutionRequest, _validate_docker_cli, _validate_docker_socket, run_sandboxed_task
from core.sandbox_policy import SandboxPolicy


class FakeProcess:
    def __init__(self, output=b"ok\n", returncode=0):
        self.stdout = io.BytesIO(output)
        self.returncode = returncode
        self.killed = False

    def wait(self, timeout=None):
        if self.killed:
            return -9
        return self.returncode

    def kill(self):
        self.killed = True


class CodingTaskRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.policy = SandboxPolicy(max_output_bytes=8, timeout_seconds=2)
        bypass = patch("core.coding_task_runner._validate_docker_socket")
        bypass.start()
        self.addCleanup(bypass.stop)

    def test_docker_socket_requires_socket_type_owner_and_safe_permissions(self):
        path = str(Path(self.tmp.name) / "docker.sock")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(path)
        _validate_docker_socket(path, expected_uid=os.getuid())
        parent = Path(path).parent
        original_parent_mode = stat.S_IMODE(parent.stat().st_mode)
        os.chmod(parent, 0o777)
        with self.assertRaises(SandboxExecutionError):
            _validate_docker_socket(path, expected_uid=os.getuid())
        os.chmod(parent, original_parent_mode)
        os.chmod(path, 0o666)
        with self.assertRaises(SandboxExecutionError):
            _validate_docker_socket(path, expected_uid=os.getuid())
        os.unlink(path)
        Path(path).write_text("not a socket")
        with self.assertRaises(SandboxExecutionError):
            _validate_docker_socket(path, expected_uid=os.getuid())

    def test_docker_cli_validation_checks_binary_and_every_parent(self):
        def metadata(mode, owner=0):
            return os.stat_result((mode, 0, 0, 1, owner, 0, 10, 0, 0, 0))

        binary = metadata(stat.S_IFREG | 0o755)
        directory = metadata(stat.S_IFDIR | 0o755)
        safe = {
            "/usr/bin/docker": binary,
            "/usr/bin": directory,
            "/usr": directory,
            "/": directory,
        }
        with patch(
            "core.coding_task_runner.os.lstat",
            side_effect=lambda path: safe[path],
        ):
            _validate_docker_cli()

        for invalid_binary in (
            metadata(stat.S_IFLNK | 0o777),
            metadata(stat.S_IFREG | 0o755, 1000),
            metadata(stat.S_IFREG | 0o775),
            metadata(stat.S_IFREG | 0o644),
        ):
            entries = dict(safe, **{"/usr/bin/docker": invalid_binary})
            with patch(
                "core.coding_task_runner.os.lstat",
                side_effect=lambda path, entries=entries: entries[path],
            ):
                with self.assertRaises(SandboxExecutionError):
                    _validate_docker_cli()

        for parent_path, invalid_parent in (
            ("/usr/bin", metadata(stat.S_IFDIR | 0o777)),
            ("/usr", metadata(stat.S_IFDIR | 0o755, 1000)),
            ("/", metadata(stat.S_IFLNK | 0o777)),
            ("/usr/bin", metadata(stat.S_IFREG | 0o755)),
        ):
            entries = dict(safe, **{parent_path: invalid_parent})
            with patch(
                "core.coding_task_runner.os.lstat",
                side_effect=lambda path, entries=entries: entries[path],
            ):
                with self.assertRaises(SandboxExecutionError):
                    _validate_docker_cli()

        for unavailable_path in ("/usr/bin/docker", "/usr/bin", "/usr", "/"):
            def fail_at_path(path, unavailable_path=unavailable_path):
                if path == unavailable_path:
                    raise FileNotFoundError(path)
                return safe[path]

            with patch("core.coding_task_runner.os.lstat", side_effect=fail_at_path):
                with self.assertRaises(SandboxExecutionError):
                    _validate_docker_cli()

    @patch("core.coding_task_runner.build_docker_argv")
    def test_actual_nul_byte_is_rejected_before_approval_or_launch(self, build):
        approve = unittest.mock.Mock(return_value=True)
        with self.assertRaises(SandboxExecutionError):
            run_sandboxed_task(
                self.policy, image="python:3.12", workspace=self.tmp.name,
                command=["python", "bad\x00arg"], approve=approve,
            )
        approve.assert_not_called()
        build.assert_not_called()

    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_remote_docker_endpoint_is_rejected_before_approval(self, build):
        approve = unittest.mock.Mock(return_value=True)
        with patch.dict("os.environ", {"DOCKER_HOST": "tcp://docker.example:2376", "DOCKER_CONTEXT": "remote"}):
            with self.assertRaisesRegex(SandboxExecutionError, "remote Docker endpoints"):
                run_sandboxed_task(
                    self.policy, image="python:3.12", workspace=self.tmp.name,
                    command=["python", "-V"], approve=approve,
                )
        approve.assert_not_called()
        build.assert_called_once()
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_unapproved_local_docker_socket_is_rejected(self, build):
        approve = unittest.mock.Mock(return_value=True)
        with patch.dict("os.environ", {"DOCKER_HOST": "unix:///tmp/attacker.sock"}):
            with self.assertRaisesRegex(SandboxExecutionError, "not an approved local endpoint"):
                run_sandboxed_task(
                    self.policy, image="python:3.12", workspace=self.tmp.name,
                    command=["python", "-V"], approve=approve,
                )
        approve.assert_not_called()
        build.assert_called_once()
    @patch("core.coding_task_runner._validate_docker_cli")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_approval_request_binds_exact_operation_and_workspace_capabilities(self, _build, _validate):
        policy = SandboxPolicy(
            capabilities=frozenset({"write_workspace"}),
            timeout_seconds=17,
            memory_mb=768,
            cpu_millis=1500,
            max_output_bytes=4096,
        )
        captured = []
        with self.assertRaises(SandboxExecutionError):
            run_sandboxed_task(
                policy,
                image="python:3.12", workspace=self.tmp.name,
                command=["python", "-V"],
                approve=lambda request: captured.append(request) or False,
            )
        self.assertEqual(len(captured), 1)
        request = captured[0]
        self.assertEqual(request.image, "python:3.12")
        self.assertEqual(request.workspace, os.path.realpath(self.tmp.name))
        self.assertEqual(request.command, ("python", "-V"))
        self.assertEqual(request.timeout_seconds, 17)
        self.assertEqual(request.memory_mb, 768)
        self.assertEqual(request.cpu_millis, 1500)
        self.assertEqual(request.max_output_bytes, 4096)
        self.assertEqual(request.capabilities, frozenset({"write_workspace"}))
        self.assertIs(type(request.capabilities), frozenset)
        with self.assertRaises(AttributeError):
            request.capabilities.add("read_workspace")

    @patch("core.coding_task_runner._kill_container")
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_requires_approval_before_launch(self, build, popen, _kill):
        with self.assertRaises(SandboxExecutionError):
            run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                               command=["python", "-V"], approve=lambda request: False)
        popen.assert_not_called()


    @patch("core.coding_task_runner._kill_container")
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_approval_requires_literal_true_not_truthy_values(self, _build, popen, _kill):
        for approval_result in (1, "true", object()):
            with self.subTest(approval_result=type(approval_result).__name__):
                with self.assertRaisesRegex(SandboxExecutionError, "explicit approval"):
                    run_sandboxed_task(
                        self.policy, image="python:3.12", workspace=self.tmp.name,
                        command=["python", "-V"], approve=lambda request, value=approval_result: value,
                    )
        popen.assert_not_called()
        _kill.assert_not_called()


    @patch("core.coding_task_runner._kill_container")
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_approval_callback_exception_fails_closed(self, build, popen, _kill):
        def broken(request):
            raise RuntimeError("approval service unavailable")
        with self.assertRaises(SandboxExecutionError):
            run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                               command=["python", "-V"], approve=broken)
        popen.assert_not_called()

    @patch("core.coding_task_runner._kill_container")
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_success_is_argv_only_and_output_is_bounded(self, build, popen, _kill):
        proc = FakeProcess(b"123456789012")
        popen.return_value = proc
        result = run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                                    command=["python", "-V"], approve=lambda request: True)
        self.assertEqual(len(result.output.encode("utf-8")), 8)
        self.assertTrue(result.output_truncated)
        self.assertIn(result.returncode, (-9, 0))  # output reader and process exit may race
        args, kwargs = popen.call_args
        self.assertIsInstance(args[0], list)
        self.assertEqual(args[0][0], "/usr/bin/docker")
        self.assertIs(kwargs["shell"], False)
        self.assertIn("--name", args[0])
        self.assertEqual(args[0][1:3], ["--host", "unix:///var/run/docker.sock"])
        self.assertNotIn("DOCKER_CONTEXT", kwargs["env"])
        self.assertNotIn("DOCKER_HOST", kwargs["env"])
        self.assertTrue(kwargs["env"])
        self.assertIsInstance(build.call_args.args[0], SandboxPolicy)
        _kill.assert_called_once()

    @patch("core.coding_task_runner._kill_container")
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_normal_output_returns_result(self, build, popen, _kill):
        popen.return_value = FakeProcess(b"ok\n", 0)
        result = run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                                    command=["python", "-V"], approve=lambda request: True)
        self.assertEqual(result.output, "ok\n")
        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.timed_out)
        self.assertFalse(result.output_truncated)
        _kill.assert_called_once()

    @patch("core.coding_task_runner._kill_container")
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_container_cleanup_runs_when_wait_raises(self, build, popen, kill_container):
        proc = FakeProcess()
        proc.wait = unittest.mock.Mock(side_effect=OSError("docker client interrupted"))
        popen.return_value = proc
        with self.assertRaises(OSError):
            run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                               command=["python", "-V"], approve=lambda request: True)
        kill_container.assert_called_once()

    @patch("core.coding_task_runner._kill_container")
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_timeout_kills_client_and_container(self, build, popen, kill_container):
        proc = FakeProcess()
        proc.wait = unittest.mock.Mock(side_effect=[subprocess.TimeoutExpired("docker", 2), -9])
        popen.return_value = proc
        result = run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                                    command=["python", "-V"], approve=lambda request: True)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.returncode, -9)
        kill_container.assert_called_once()

    @patch("core.coding_task_runner._kill_container", return_value=False)
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_cleanup_failure_fails_closed(self, _build, popen, _kill):
        popen.return_value = FakeProcess(b"ok\\n", 0)
        with self.assertRaises(SandboxExecutionError):
            run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                               command=["python", "-V"], approve=lambda request: True)

    @patch("core.coding_task_runner.build_docker_argv")
    def test_command_argument_count_and_size_are_bounded(self, build):
        with self.assertRaises(SandboxExecutionError):
            run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                               command=["python"] + ["x"] * 64, approve=lambda request: True)
        with self.assertRaises(SandboxExecutionError):
            run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                               command=["python", "x" * 2049], approve=lambda request: True)
        build.assert_not_called()

    def test_missing_approval_callback_is_rejected(self):
        with self.assertRaises(SandboxExecutionError):
            run_sandboxed_task(self.policy, image="python:3.12", workspace=self.tmp.name,
                               command=["python", "-V"], approve=None)

    @patch("core.coding_task_runner._kill_container")
    @patch("core.coding_task_runner.subprocess.Popen")
    @patch("core.coding_task_runner.build_docker_argv", return_value=["docker", "run", "python:3.12", "python", "-V"])
    def test_approval_receives_exact_execution_intent(self, build, popen, _kill):
        seen = []
        proc = FakeProcess(b"ok\n", 0)
        popen.return_value = proc
        result = run_sandboxed_task(
            self.policy, image="python:3.12", workspace=self.tmp.name,
            command=["python", "-V"], approve=lambda request: seen.append(request) or True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(seen), 1)
        self.assertIsInstance(seen[0], SandboxExecutionRequest)
        self.assertEqual(seen[0].command, ("python", "-V"))
        self.assertEqual(seen[0].workspace, str(Path(self.tmp.name).resolve()))
        self.assertEqual(seen[0].timeout_seconds, self.policy.timeout_seconds)


if __name__ == "__main__":
    unittest.main()
