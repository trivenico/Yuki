"""Tests for bounded streaming collection; authored but not executed."""
import os
import sys
import unittest

from core.sandbox_command_collector import BoundedCommandError, run_bounded_command


@unittest.skipUnless(os.name == "posix", "collector requires POSIX process groups")
class BoundedCommandCollectorTests(unittest.TestCase):
    def run_python(self, source, **kwargs):
        return run_bounded_command(
            (sys.executable, "-c", source),
            allowed_executables=(sys.executable,),
            environment={},
            **kwargs,
        )

    def test_collects_stdout_and_stderr_separately(self):
        result = self.run_python(
            "import sys; sys.stdout.write('out'); sys.stderr.write('err')"
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"out")
        self.assertEqual(result.stderr, b"err")

    def test_enforces_combined_output_limit_while_streaming(self):
        with self.assertRaisesRegex(BoundedCommandError, "output_limit_exceeded"):
            self.run_python(
                "import sys; sys.stdout.write('x'*100000); sys.stderr.write('y'*100000)",
                max_output_bytes=1024,
            )

    def test_enforces_timeout(self):
        with self.assertRaisesRegex(BoundedCommandError, "timeout"):
            self.run_python("import time; time.sleep(10)", timeout_seconds=0.2)

    def test_rejects_unallowlisted_executable_and_shell_metacharacters_are_data(self):
        with self.assertRaisesRegex(BoundedCommandError, "not_allowlisted"):
            run_bounded_command(
                ("/bin/echo", "safe"),
                allowed_executables=(),
                environment={},
            )
        result = run_bounded_command(
            (sys.executable, "-c", "import sys; print(sys.argv[1])", "; touch /tmp/yuki-no"),
            allowed_executables=(sys.executable,),
            environment={},
        )
        self.assertEqual(result.stdout.strip(), b"; touch /tmp/yuki-no")

    def test_timeout_cleans_descendant_holding_pipe_open(self):
        source = (
            "import subprocess, sys; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])"
        )
        with self.assertRaisesRegex(BoundedCommandError, "timeout"):
            self.run_python(source, timeout_seconds=0.3)

    def test_rejects_inherited_environment_and_invalid_bounds(self):
        with self.assertRaisesRegex(BoundedCommandError, "environment_invalid"):
            run_bounded_command(
                (sys.executable, "-c", "pass"),
                allowed_executables=(sys.executable,),
                environment={"PYTHONPATH": "/tmp"},
            )
        with self.assertRaisesRegex(BoundedCommandError, "output_limit_invalid"):
            self.run_python("pass", max_output_bytes=0)

    def test_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(BoundedCommandError, "nonzero_exit"):
            self.run_python("raise SystemExit(3)")


if __name__ == "__main__":
    unittest.main()
