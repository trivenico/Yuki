"""Tests for conservative selected-workspace path checks."""
import tempfile
import unittest
from pathlib import Path

from core.device_workspace_policy import (
    WorkspacePathDenied,
    resolve_selected_workspace_path,
)


class DeviceWorkspacePolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        (self.root / "README.md").write_text("safe", encoding="utf-8")

    def _resolve(self, value, roots=None):
        return resolve_selected_workspace_path(
            self.root, value, allowed_roots=roots or [self.root],
        )

    def test_resolves_existing_file_inside_exact_approved_root(self):
        expected = (self.root / "README.md").resolve(strict=True)
        self.assertEqual(self._resolve("README.md"), expected)

    def test_rejects_absolute_traversal_and_non_normalized_paths(self):
        for value in (
            "../outside.txt", "sub/../../outside.txt", "/etc/passwd",
            r"..\outside.txt", r"C:\Windows\win.ini", "./README.md",
            "folder//file.txt", "folder/../README.md", "file:stream",
        ):
            with self.subTest(value=value), self.assertRaises(WorkspacePathDenied):
                self._resolve(value)

    def test_rejects_unapproved_workspace_root(self):
        other = Path(self.tmp.name) / "other"
        other.mkdir()
        with self.assertRaisesRegex(WorkspacePathDenied, "not_approved"):
            self._resolve("README.md", roots=[other])

    def test_rejects_missing_target(self):
        with self.assertRaises(WorkspacePathDenied):
            self._resolve("missing.txt")

    def test_rejects_symlink_components(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret", encoding="utf-8")
        link = self.root / "linked"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable on this runner")
        with self.assertRaisesRegex(WorkspacePathDenied, "symlink_or_reparse"):
            self._resolve("linked/secret.txt")

    def test_rejects_workspace_root_symlink(self):
        alias = Path(self.tmp.name) / "workspace-alias"
        try:
            alias.symlink_to(self.root, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable on this runner")
        with self.assertRaisesRegex(WorkspacePathDenied, "root_link"):
            resolve_selected_workspace_path(alias, "README.md", allowed_roots=[self.root])

    def test_rejects_symlinked_ancestor_of_workspace_root(self):
        alias_parent = Path(self.tmp.name) / "parent-alias"
        try:
            alias_parent.symlink_to(Path(self.tmp.name), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable on this runner")
        aliased_root = alias_parent / "workspace"
        with self.assertRaisesRegex(WorkspacePathDenied, "root_link"):
            resolve_selected_workspace_path(
                aliased_root, "README.md", allowed_roots=[self.root],
            )

    def test_rejects_symlinked_ancestor_in_approved_root(self):
        alias_parent = Path(self.tmp.name) / "approved-parent-alias"
        try:
            alias_parent.symlink_to(Path(self.tmp.name), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation unavailable on this runner")
        with self.assertRaisesRegex(WorkspacePathDenied, "not_approved"):
            resolve_selected_workspace_path(
                self.root, "README.md", allowed_roots=[alias_parent / "workspace"],
            )


if __name__ == "__main__":
    unittest.main()
