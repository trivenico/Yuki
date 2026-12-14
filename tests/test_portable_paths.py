import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.portable_paths import (
    _is_reparse_point, config_path, data_root, desktop_data_root, ensure_private_directory,
    workspace_path,
)


class PortablePathTests(unittest.TestCase):
    def test_default_data_root_is_repository_root(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(data_root(), Path(__file__).resolve().parents[1])

    def test_external_home_receives_relative_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"YUKI_HOME": directory}, clear=True):
                self.assertEqual(data_root(), Path(directory).resolve())
                self.assertEqual(desktop_data_root(), (Path(directory) / ".yuki").resolve())
                self.assertEqual(workspace_path("./yuki_workspace"), (Path(directory) / "yuki_workspace").resolve())

    def test_absolute_workspace_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            absolute = Path(directory).resolve()
            with patch.dict(os.environ, {"YUKI_HOME": "/not-used"}, clear=True):
                self.assertEqual(workspace_path(str(absolute)), absolute)

    def test_config_override_can_be_absolute(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "portable-config.yaml"
            config.write_text("name: Yuki\n", encoding="utf-8")
            with patch.dict(os.environ, {"YUKI_CONFIG": str(config)}, clear=True):
                self.assertEqual(config_path(), config.resolve())

    def test_windows_reparse_point_attribute_is_detected(self):
        self.assertTrue(_is_reparse_point(SimpleNamespace(st_file_attributes=0x400)))
        self.assertFalse(_is_reparse_point(SimpleNamespace(st_file_attributes=0)))
        self.assertFalse(_is_reparse_point(SimpleNamespace()))

    def test_private_directory_rejects_symlink_component(self):
        if os.name != "posix":
            self.skipTest("POSIX symlink fixture")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actual = root / "actual"
            actual.mkdir()
            link = root / "linked"
            link.symlink_to(actual, target_is_directory=True)
            with self.assertRaisesRegex(OSError, "must not contain links"):
                ensure_private_directory(link / "nested")

    def test_private_directory_creates_nested_components(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "one" / "two"
            self.assertEqual(ensure_private_directory(target), target)
            self.assertTrue(target.is_dir())
            if os.name == "posix":
                self.assertEqual(target.stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
