import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.portable_paths import (
    config_path, data_root, desktop_data_root, validate_portable_relative_path,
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

    def test_portable_relative_paths_reject_windows_special_names_and_ads(self):
        for value in (
            "../escape", "/absolute/path", "folder\\\\escape.txt",
            "C:drive-relative.txt", "folder/file:stream", "folder/CON.txt",
            "folder/CONIN$.txt",
            "folder/name.", "folder/name ", "folder/bad?.txt",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_portable_relative_path(value)

    def test_portable_relative_paths_reject_noncanonical_unicode_normalization(self):
        with self.assertRaisesRegex(ValueError, "component_unsafe"):
            validate_portable_relative_path("references/nai\\u0308ve.md")

    def test_portable_relative_paths_accept_nested_unicode_data_files(self):
        self.assertEqual(
            validate_portable_relative_path("references/naïve résumé.md"),
            "references/naïve résumé.md",
        )

    def test_config_override_can_be_absolute(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "portable-config.yaml"
            config.write_text("name: Yuki\n", encoding="utf-8")
            with patch.dict(os.environ, {"YUKI_CONFIG": str(config)}, clear=True):
                self.assertEqual(config_path(), config.resolve())


if __name__ == "__main__":
    unittest.main()
