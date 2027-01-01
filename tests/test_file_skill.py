import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skills import file_skill
from skills.file_skill import FileSkill


class FileSkillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        (self.root / "folder").mkdir()
        (self.root / "note.txt").write_text("private body", encoding="utf-8")
        self.skill = FileSkill(self.root)

    def tearDown(self):
        self.skill.close()
        self.tmp.cleanup()

    @unittest.skipUnless(file_skill.SECURE_DESCRIPTOR_ACCESS, "secure descriptor access unavailable")
    def test_lists_only_bounded_entry_metadata_and_never_file_contents(self):
        result = self.skill.execute(".")
        self.assertTrue(result.ok)
        self.assertEqual(result.data["path"], ".")
        self.assertEqual(
            result.data["entries"],
            [{"name": "folder", "type": "directory"}, {"name": "note.txt", "type": "file"}],
        )
        self.assertNotIn("private body", repr(result.data))
        self.assertTrue(result.data["read_only"])

    @unittest.skipUnless(file_skill.SECURE_DESCRIPTOR_ACCESS, "secure descriptor access unavailable")
    def test_nested_directory_is_opened_relative_to_pinned_root(self):
        (self.root / "folder" / "child.txt").touch()
        result = self.skill.execute("folder")
        self.assertTrue(result.ok)
        self.assertEqual(result.data["path"], "folder")
        self.assertEqual(result.data["entries"], [{"name": "child.txt", "type": "file"}])

    @unittest.skipUnless(file_skill.SECURE_DESCRIPTOR_ACCESS, "secure descriptor access unavailable")
    def test_rejects_traversal_absolute_paths_and_sensitive_directories(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        for path in ("../outside", str(outside), ".ssh", ".env", "folder/../../outside"):
            with self.subTest(path=path):
                self.assertFalse(self.skill.execute(path).ok)

    @unittest.skipUnless(file_skill.SECURE_DESCRIPTOR_ACCESS, "secure descriptor access unavailable")
    def test_symlink_directory_is_not_followed(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").touch()
        link = self.root / "outside-link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("symlink creation unavailable")
        self.assertFalse(self.skill.execute("outside-link").ok)
        result = self.skill.execute(".")
        self.assertNotIn("outside-link", [entry["name"] for entry in result.data["entries"]])

    @unittest.skipUnless(file_skill.SECURE_DESCRIPTOR_ACCESS, "secure descriptor access unavailable")
    def test_workspace_root_replacement_does_not_redirect_pinned_handle(self):
        moved = self.root.with_name("workspace-original")
        outside = Path(self.tmp.name) / "replacement"
        outside.mkdir()
        (outside / "attacker.txt").touch()
        self.root.rename(moved)
        try:
            self.root.symlink_to(outside, target_is_directory=True)
        except OSError:
            moved.rename(self.root)
            self.skipTest("symlink creation unavailable")
        result = self.skill.execute(".")
        self.assertTrue(result.ok)
        names = [entry["name"] for entry in result.data["entries"]]
        self.assertIn("note.txt", names)
        self.assertNotIn("attacker.txt", names)

    def test_unsupported_platform_fails_closed(self):
        with patch("skills.file_skill.SECURE_DESCRIPTOR_ACCESS", False):
            skill = FileSkill(self.root)
        try:
            result = skill.execute(".")
            self.assertFalse(result.ok)
            self.assertIn("unavailable", result.message)
        finally:
            skill.close()

    @unittest.skipUnless(file_skill.SECURE_DESCRIPTOR_ACCESS, "secure descriptor access unavailable")
    def test_entry_count_is_bounded(self):
        for index in range(105):
            (self.root / f"entry-{index:03}.txt").touch()
        result = self.skill.execute(".")
        self.assertTrue(result.ok)
        self.assertLessEqual(len(result.data["entries"]), 100)
        self.assertTrue(result.data["truncated"])

    def test_overlong_path_is_rejected_instead_of_truncated(self):
        result = self.skill.execute("x" * 1001)
        self.assertFalse(result.ok)
        self.assertIn("1000", result.message)

    @unittest.skipUnless(file_skill.SECURE_DESCRIPTOR_ACCESS, "secure descriptor access unavailable")
    def test_listing_does_not_follow_symlink_entries(self):
        outside = Path(self.tmp.name) / "external.txt"
        outside.write_text("secret", encoding="utf-8")
        link = self.root / "external-link"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("symlink creation unavailable")
        result = self.skill.execute(".")
        self.assertNotIn("external-link", [entry["name"] for entry in result.data["entries"]])


if __name__ == "__main__":
    unittest.main()
