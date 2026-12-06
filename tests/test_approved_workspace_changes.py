import hashlib
import os
import sys
import time
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from automation.approved_workspace_changes import (
    ApprovedTestRunner,
    ApprovedWorkspaceChanges,
    FileChange,
    WorkspaceChangeError,
)
from automation.authorized_read_tools import ToolAuthorizationError, ToolInputError, ToolPrincipal


class ApprovedWorkspaceChangesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "sample.py"
        self.file.write_text("VALUE = 1\n", encoding="utf-8")
        (self.root / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
        self.principal = ToolPrincipal("alice", frozenset({"workspace:write", "tests:execute"}))
        self.audit_events = []
        self.approved = True
        self.approval_calls = []

    def trusted(self, principal):
        return principal.actor_id == "alice"

    def approve(self, actor, change_id, digest):
        self.approval_calls.append((actor, change_id, digest))
        return self.approved

    def service(self, allowed=("sample.py",)):
        return ApprovedWorkspaceChanges(
            self.root, trusted_principal=self.trusted, approve_change=self.approve,
            audit=self.audit_events.append, allowed_paths=allowed,
        )

    def change(self, path="sample.py", content="VALUE = 2\n"):
        old = (self.root / path).read_bytes()
        return FileChange(path, hashlib.sha256(old).hexdigest(), content)

    def test_edit_requires_permission_and_digest_bound_approval(self):
        result = self.service().apply(principal=self.principal, changes=[self.change()])
        self.assertEqual(self.file.read_text(encoding="utf-8"), "VALUE = 2\n")
        self.assertEqual(result.changed_paths, ("sample.py",))
        self.assertEqual(self.approval_calls[0][2], result.content_digest)
        self.assertEqual(self.audit_events[-1]["outcome"], "succeeded")

    def test_denied_approval_does_not_change_file(self):
        self.approved = False
        with self.assertRaises(ToolAuthorizationError):
            self.service().apply(principal=self.principal, changes=[self.change()])
        self.assertEqual(self.file.read_text(encoding="utf-8"), "VALUE = 1\n")

    def test_stale_content_digest_rejected(self):
        change = self.change()
        self.file.write_text("VALUE = 99\n", encoding="utf-8")
        with self.assertRaises(WorkspaceChangeError):
            self.service().apply(principal=self.principal, changes=[change])
        self.assertEqual(self.approval_calls, [])

    def test_unlisted_secret_and_parent_paths_rejected(self):
        with self.assertRaises(ToolAuthorizationError):
            self.service().apply(principal=self.principal, changes=[self.change(path=".env", content="x")])
        with self.assertRaises(ToolInputError):
            self.service(allowed=("../outside.py",)).apply(
                principal=self.principal,
                changes=[FileChange("../outside.py", "0" * 64, "x")],
            )

    def test_symlink_paths_rejected(self):
        target = self.root / "target.py"
        target.write_text("x=1\n", encoding="utf-8")
        link = self.root / "link.py"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ToolInputError):
            self.service(allowed=("link.py",)).apply(
                principal=self.principal, changes=[self.change(path="link.py", content="x=2\n")]
            )

    def test_missing_permission_and_audit_failure_fail_closed(self):
        read_only = ToolPrincipal("alice", frozenset({"workspace:read"}))
        with self.assertRaises(ToolAuthorizationError):
            self.service().apply(principal=read_only, changes=[self.change()])
        broken = ApprovedWorkspaceChanges(
            self.root, trusted_principal=self.trusted, approve_change=self.approve,
            audit=lambda _event: (_ for _ in ()).throw(OSError("audit down")),
            allowed_paths=("sample.py",),
        )
        with self.assertRaises(RuntimeError):
            broken.apply(principal=self.principal, changes=[self.change()])
        self.assertEqual(self.file.read_text(encoding="utf-8"), "VALUE = 1\n")

    @unittest.skipUnless(os.name == "posix", "POSIX file modes are not portable")
    def test_rollback_restores_original_file_mode(self):
        second = self.root / "second.py"
        second.write_text("SECOND = 1\n", encoding="utf-8")
        os.chmod(self.file, 0o640)
        os.chmod(second, 0o604)
        first_change = self.change()
        second_change = FileChange(
            "second.py", hashlib.sha256(second.read_bytes()).hexdigest(), "SECOND = 2\n"
        )
        service = self.service(allowed=("sample.py", "second.py"))
        real_replace = os.replace
        calls = 0

        def fail_second_replace(source, destination):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated second-file replacement failure")
            return real_replace(source, destination)

        with patch("automation.approved_workspace_changes.os.replace", side_effect=fail_second_replace):
            with self.assertRaises(WorkspaceChangeError):
                service.apply(principal=self.principal, changes=[first_change, second_change])

        self.assertEqual(self.file.read_text(encoding="utf-8"), "VALUE = 1\n")
        self.assertEqual(second.read_text(encoding="utf-8"), "SECOND = 1\n")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o640)
        self.assertEqual(second.stat().st_mode & 0o777, 0o604)

    def test_duplicate_paths_and_excessive_changes_rejected(self):
        change = self.change()
        with self.assertRaises(ToolAuthorizationError):
            self.service().apply(principal=self.principal, changes=[change, change])
        with self.assertRaises(ToolInputError):
            self.service().apply(principal=self.principal, changes=[change] * 9)


class ApprovedTestRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "test_sample.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            " def test_ok(self): self.assertEqual(2 + 2, 4)\n"
            "if __name__ == '__main__': unittest.main()\n",
            encoding="utf-8",
        )
        self.audit_events = []
        self.approved = True
        self.calls = []
        self.principal = ToolPrincipal("alice", frozenset({"tests:execute"}))

    def runner(self, modules=("test_sample",), timeout=10):
        return ApprovedTestRunner(
            self.root, trusted_principal=lambda p: p.actor_id == "alice",
            approve_run=lambda actor, run_id, digest: (
                self.calls.append((actor, run_id, digest)) or self.approved
            ),
            audit=self.audit_events.append, allowed_test_modules=modules,
            timeout_seconds=timeout,
        )

    def test_allowlisted_test_runs_without_shell_and_records_result(self):
        result = self.runner().run(principal=self.principal, test_module="test_sample")
        self.assertEqual(result.exit_code, 0)
        self.assertFalse(result.timed_out)
        self.assertIn("OK", result.stderr + result.stdout)
        self.assertEqual(self.audit_events[0]["outcome"], "started")
        self.assertEqual(self.audit_events[-1]["outcome"], "succeeded")

    def test_unknown_target_or_denied_approval_does_not_execute(self):
        with self.assertRaises(ToolAuthorizationError):
            self.runner().run(principal=self.principal, test_module="other_module")
        self.approved = False
        with self.assertRaises(ToolAuthorizationError):
            self.runner().run(principal=self.principal, test_module="test_sample")
        self.assertFalse(any(event["outcome"] == "started" for event in self.audit_events))

    def test_test_source_digest_is_part_of_approval(self):
        self.runner().run(principal=self.principal, test_module="test_sample")
        self.assertEqual(len(self.calls[0][2]), 64)
        (self.root / "test_sample.py").write_text("import unittest\n", encoding="utf-8")
        self.runner().run(principal=self.principal, test_module="test_sample")
        self.assertNotEqual(self.calls[0][2], self.calls[1][2])

    def test_package_initializer_is_bound_to_test_approval(self):
        package = self.root / "sample_pkg"
        package.mkdir()
        initializer = package / "__init__.py"
        initializer.write_text("PACKAGE_VERSION = 1\n", encoding="utf-8")
        (package / "test_sample.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            " def test_ok(self): self.assertEqual(2 + 2, 4)\n",
            encoding="utf-8",
        )
        runner = self.runner(modules=("sample_pkg.test_sample",))
        runner.run(principal=self.principal, test_module="sample_pkg.test_sample")
        first_digest = self.calls[-1][2]
        initializer.write_text("PACKAGE_VERSION = 2\n", encoding="utf-8")
        runner.run(principal=self.principal, test_module="sample_pkg.test_sample")
        self.assertNotEqual(first_digest, self.calls[-1][2])

    def test_package_initializer_change_after_approval_blocks_execution(self):
        package = self.root / "sample_pkg"
        package.mkdir()
        initializer = package / "__init__.py"
        initializer.write_text("PACKAGE_VERSION = 1\n", encoding="utf-8")
        (package / "test_sample.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            " def test_ok(self): self.assertEqual(2 + 2, 4)\n",
            encoding="utf-8",
        )
        runner = self.runner(modules=("sample_pkg.test_sample",))
        def mutate_after_approval(actor, run_id, digest):
            self.calls.append((actor, run_id, digest))
            initializer.write_text("PACKAGE_VERSION = 99\n", encoding="utf-8")
            return True
        runner.approve_run = mutate_after_approval
        with self.assertRaises(WorkspaceChangeError):
            runner.run(principal=self.principal, test_module="sample_pkg.test_sample")
        self.assertFalse(any(event["outcome"] == "started" for event in self.audit_events))

    def test_timeout_is_bounded(self):
        (self.root / "test_sample.py").write_text(
            "import time, unittest\nclass T(unittest.TestCase):\n"
            " def test_slow(self): time.sleep(2)\n",
            encoding="utf-8",
        )
        result = self.runner(timeout=1).run(principal=self.principal, test_module="test_sample")
        self.assertTrue(result.timed_out)
        self.assertEqual(result.exit_code, 124)

    def test_output_capture_is_bounded(self):
        (self.root / "test_sample.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n"
            " def test_noisy(self): print('X' * 200000)\n",
            encoding="utf-8",
        )
        result = self.runner().run(principal=self.principal, test_module="test_sample")
        self.assertLessEqual(len(result.stdout.encode("utf-8")), 64 * 1024)
        self.assertLessEqual(len(result.stderr.encode("utf-8")), 64 * 1024)

    @unittest.skipUnless(os.name == "posix", "process-group termination is POSIX-specific")
    def test_timeout_terminates_spawned_test_processes(self):
        marker = self.root / "child-survived.txt"
        child = (
            "import time; time.sleep(2); "
            f"open({str(marker)!r}, 'w', encoding='utf-8').write('survived')"
        )
        (self.root / "test_sample.py").write_text(
            "import subprocess, sys, time, unittest\n"
            "class T(unittest.TestCase):\n"
            f" def test_spawn(self): subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(10)\n",
            encoding="utf-8",
        )
        result = self.runner(timeout=1).run(principal=self.principal, test_module="test_sample")
        self.assertTrue(result.timed_out)
        time.sleep(2.2)
        self.assertFalse(marker.exists())

    def test_runner_executes_from_private_approved_snapshot(self):
        (self.root / "application_module.py").write_text("VALUE = 42\n", encoding="utf-8")
        (self.root / "test_sample.py").write_text(
            "import pathlib, unittest, application_module\n"
            "class T(unittest.TestCase):\n"
            " def test_snapshot(self):\n"
            "  self.assertEqual(application_module.VALUE, 42)\n"
            "  self.assertTrue(pathlib.Path.cwd().samefile(pathlib.Path(__file__).resolve().parent))\n",
            encoding="utf-8",
        )
        result = self.runner().run(principal=self.principal, test_module="test_sample")
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(self.audit_events[0]["outcome"], "started")
        self.assertEqual(self.audit_events[-1]["outcome"], "succeeded")
        self.assertNotIn(str(self.root), result.stdout + result.stderr)

    def test_runner_rejects_snapshot_over_size_limit(self):
        (self.root / "test_sample.py").write_text("import unittest\n", encoding="utf-8")
        (self.root / "large_module.py").write_bytes(b"x" * 257)
        with patch("automation.approved_workspace_changes._MAX_TEST_SNAPSHOT_BYTES", 256):
            with self.assertRaises(ToolInputError):
                self.runner().run(principal=self.principal, test_module="test_sample")
        self.assertFalse(any(event["outcome"] == "started" for event in self.audit_events))

    def test_process_launch_failure_records_terminal_failure(self):
        with patch("automation.approved_workspace_changes.subprocess.Popen", side_effect=OSError("launch failed")):
            with self.assertRaises(OSError):
                self.runner().run(principal=self.principal, test_module="test_sample")
        self.assertEqual(
            [event["outcome"] for event in self.audit_events],
            ["started", "failed"],
        )

    def test_invalid_allowlist_and_timeout_rejected(self):
        with self.assertRaises(ValueError):
            self.runner(modules=("test_sample; rm -rf /",))
        with self.assertRaises(ValueError):
            self.runner(timeout=121)


if __name__ == "__main__":
    unittest.main()
