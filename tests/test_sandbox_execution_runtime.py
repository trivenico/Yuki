import os
import sys
import tempfile
import unittest
from pathlib import Path

from automation.sandbox_execution_runtime import build_sandbox_execution_runtime
from core.auth import BuiltInAuthService


class SandboxExecutionRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(
            str(self.root / "auth.sqlite3"), password_iterations=100_000,
        )
        self.image = "registry.example/yuki@sha256:" + "a" * 64

    def _config(self, **overrides):
        config = {
            "workspace": str(self.root),
            "sandbox_execution_enabled": True,
            "sandbox_execution_allowed_images": [self.image],
            "sandbox_execution_docker_binary": str(Path(sys.executable).resolve()),
            "sandbox_execution_workspace": "sandbox-workspace",
            "sandbox_execution_worker_id": "runtime-test-worker",
        }
        config.update(overrides)
        return config

    def test_disabled_runtime_is_not_constructed(self):
        self.assertIsNone(build_sandbox_execution_runtime(
            {"workspace": str(self.root), "sandbox_execution_enabled": False},
            auth_service=None,
        ))

    @unittest.skipUnless(os.name == "posix", "sandbox runtime is POSIX-only")
    def test_enabled_runtime_builds_owner_bound_services_without_starting_worker(self):
        runtime = build_sandbox_execution_runtime(
            self._config(), auth_service=self.auth,
        )
        self.addCleanup(runtime.close)
        self.assertTrue(runtime.sandbox.enabled)
        self.assertEqual(runtime.sandbox.allowed_images, frozenset({self.image}))
        self.assertEqual(runtime.sandbox.workspace, self.root / "sandbox-workspace")
        self.assertIs(runtime.worker.engine, runtime.engine)
        self.assertIs(runtime.submission_service.worker, runtime.worker)
        self.assertFalse(runtime._closed)

    @unittest.skipUnless(os.name == "posix", "sandbox runtime is POSIX-only")
    def test_workspace_must_remain_inside_yuki_workspace(self):
        outside = self.root.parent / (self.root.name + "-outside")
        outside.mkdir()
        self.addCleanup(lambda: outside.rmdir())
        with self.assertRaisesRegex(ValueError, "contained within"):
            build_sandbox_execution_runtime(
                self._config(sandbox_execution_workspace=str(outside)),
                auth_service=self.auth,
            )

    @unittest.skipUnless(os.name == "posix", "sandbox runtime is POSIX-only")
    def test_mutable_image_and_missing_docker_executable_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "image allow-list"):
            build_sandbox_execution_runtime(
                self._config(sandbox_execution_allowed_images=["python:latest"]),
                auth_service=self.auth,
            )
        with self.assertRaisesRegex(ValueError, "Docker executable"):
            build_sandbox_execution_runtime(
                self._config(sandbox_execution_docker_binary="docker"),
                auth_service=self.auth,
            )


if __name__ == "__main__":
    unittest.main()
