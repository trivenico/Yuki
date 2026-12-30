import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import core.config as config_module
import main as launcher
from core.config import load_config
from core.portable_paths import config_path, data_root


class CliPackagingTests(unittest.TestCase):
    def test_installed_layout_uses_user_owned_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "site-packages"
            root.mkdir()
            with patch("core.portable_paths.REPOSITORY_ROOT", root), patch.dict(os.environ, {"APPDATA": str(Path(directory) / "roaming"), "LOCALAPPDATA": str(Path(directory) / "local"), "USERPROFILE": directory, "HOME": directory}, clear=True):
                self.assertNotEqual(config_path(), (root / "config.yaml").resolve())
                self.assertNotEqual(data_root(), root.resolve())
                self.assertTrue(config_path().is_absolute())
                self.assertTrue(data_root().is_absolute())

    def test_default_config_is_created_once_for_installed_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "config" / "yuki.yaml"
            with patch.object(config_module, "resolve_config_path", return_value=target), patch.dict(os.environ, {}, clear=True):
                loaded = load_config()
                self.assertEqual(loaded["name"], "Yuki")
                self.assertTrue(target.is_file())
                original = target.read_text(encoding="utf-8")
                target.write_text(original + "\n# owner customization\n", encoding="utf-8")
                load_config()
                self.assertIn("# owner customization", target.read_text(encoding="utf-8"))

    def test_explicit_config_path_is_not_silently_created(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.yaml"
            with self.assertRaises(RuntimeError):
                load_config(path=missing)
            self.assertFalse(missing.exists())

    def test_project_metadata_exposes_stable_console_entrypoint(self):
        metadata = Path(__file__).resolve().parents[1] / "pyproject.toml"
        content = metadata.read_text(encoding="utf-8")
        self.assertIn('name = "yuki-ai-assistant"', content)
        self.assertIn('yuki = "main:main"', content)
        self.assertIn('"main"', content)
        self.assertIn('"integrated_terminal"', content)
        self.assertIn('"yuki_cli"', content)
        self.assertIn('"api*"', content)
        self.assertIn("web = [", content)
        self.assertIn('"uvicorn[standard]>=0.30,<1.0"', content)
        self.assertIn("ui = [", content)
        for asset in ('"web/*.html"', '"web/*.js"', '"web/*.css"'):
            self.assertIn(asset, content)
        self.assertIn('core = ["default_config.yaml"]', content)

    def test_cli_dispatch_is_lazy_and_returns_cli_exit_code(self):
        run_cli = Mock(return_value=7)
        with patch.dict(sys.modules, {"yuki_cli": SimpleNamespace(run_cli=run_cli)}):
            self.assertEqual(launcher.main(["doctor"]), 7)
        run_cli.assert_called_once_with(["doctor"])

    def test_chat_dispatch_is_lazy_and_uses_shared_application_runtime(self):
        chat_main = Mock(return_value=6)
        with patch.dict(sys.modules, {
            "core.yuki_application_runtime": SimpleNamespace(run_local_chat=chat_main),
        }):
            self.assertEqual(launcher.main(["chat"]), 6)
        chat_main.assert_called_once_with()

    def test_chat_dispatch_rejects_extra_arguments(self):
        chat_main = Mock(return_value=6)
        with patch.dict(sys.modules, {
            "core.yuki_application_runtime": SimpleNamespace(run_local_chat=chat_main),
        }):
            self.assertEqual(launcher.main(["chat", "--unknown"]), 2)
        chat_main.assert_not_called()

    def test_standby_dispatch_is_lazy_and_starts_integrated_terminal(self):
        terminal_main = Mock()
        with patch.dict(sys.modules, {"integrated_terminal": SimpleNamespace(main=terminal_main)}):
            self.assertEqual(launcher.main(["standby"]), 0)
        terminal_main.assert_called_once_with()

    def test_standby_dispatch_rejects_extra_arguments(self):
        terminal_main = Mock()
        with patch.dict(sys.modules, {"integrated_terminal": SimpleNamespace(main=terminal_main)}):
            self.assertEqual(launcher.main(["standby", "--unknown"]), 2)
        terminal_main.assert_not_called()

    def test_desktop_dispatch_is_lazy_and_returns_desktop_exit_code(self):
        desktop_run = Mock(return_value=9)
        with patch.dict(sys.modules, {"ui.desktop.launch": SimpleNamespace(run=desktop_run)}):
            self.assertEqual(launcher.main(["desktop"]), 9)
        desktop_run.assert_called_once_with()

    def test_desktop_dispatch_rejects_unhandled_arguments(self):
        desktop_run = Mock(return_value=9)
        with patch.dict(sys.modules, {"ui.desktop.launch": SimpleNamespace(run=desktop_run)}):
            self.assertEqual(launcher.main(["desktop", "--unknown"]), 2)
        desktop_run.assert_not_called()

    def test_terminal_dispatch_is_lazy_and_preserves_legacy_surface(self):
        terminal_main = Mock()
        with patch.dict(sys.modules, {"integrated_terminal": SimpleNamespace(main=terminal_main)}):
            self.assertEqual(launcher.main([]), 0)
        terminal_main.assert_called_once_with()

    def test_launcher_imports_without_loading_optional_runtime_modules(self):
        # The canonical entrypoint is intentionally limited to stdlib imports;
        # selecting a surface is what loads its optional implementation.
        source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("from companion", source)
        self.assertNotIn("from voice", source)
        self.assertNotIn("from defense", source)
        self.assertIn("from integrated_terminal import main", source)
        self.assertIn("from yuki_cli import run_cli", source)


if __name__ == "__main__":
    unittest.main()
