"""Contract tests for the canonical Yuki entry-point dispatcher."""
from __future__ import annotations

import io
import sys
import types
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

import main


def _module(name: str, **attributes: object) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


class MainEntrypointTests(unittest.TestCase):
    def test_chat_dispatch_is_lazy_and_returns_runtime_exit_code(self) -> None:
        run_chat = Mock(return_value=6)
        runtime = _module("core.yuki_application_runtime", run_local_chat=run_chat)
        core = _module("core")
        core.__path__ = []
        with patch.dict(sys.modules, {
            "core": core,
            "core.yuki_application_runtime": runtime,
        }):
            self.assertEqual(main.main(["chat"]), 6)
        run_chat.assert_called_once_with()

    def test_chat_rejects_extra_arguments_before_import(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr), patch.dict(sys.modules, {
            "core.yuki_application_runtime": None,
        }):
            self.assertEqual(main.main(["chat", "unexpected"]), 2)
        self.assertIn("chat command", stderr.getvalue())

    def test_terminal_aliases_dispatch_without_forwarding_arguments(self) -> None:
        terminal_main = Mock()
        terminal = _module("integrated_terminal", main=terminal_main)
        with patch.dict(sys.modules, {"integrated_terminal": terminal}):
            for command in ("standby", "terminal"):
                with self.subTest(command=command):
                    self.assertEqual(main.main([command]), 0)
        self.assertEqual(terminal_main.call_count, 2)
        terminal_main.assert_called_with()

    def test_empty_arguments_launch_guarded_terminal(self) -> None:
        terminal_main = Mock()
        terminal = _module("integrated_terminal", main=terminal_main)
        with patch.dict(sys.modules, {"integrated_terminal": terminal}):
            self.assertEqual(main.main([]), 0)
        terminal_main.assert_called_once_with()

    def test_desktop_dispatch_returns_launcher_exit_code(self) -> None:
        desktop_run = Mock(return_value=7)
        launch = _module("ui.desktop.launch", run=desktop_run)
        desktop = _module("ui.desktop", launch=launch)
        ui = _module("ui", desktop=desktop)
        ui.__path__ = []
        desktop.__path__ = []
        with patch.dict(sys.modules, {
            "ui": ui, "ui.desktop": desktop, "ui.desktop.launch": launch,
        }):
            self.assertEqual(main.main(["desktop"]), 7)
        desktop_run.assert_called_once_with()

    def test_web_dispatch_returns_launcher_exit_code(self) -> None:
        web_main = Mock(return_value=None)
        launcher = _module("api.launcher", main=web_main)
        api = _module("api", launcher=launcher)
        api.__path__ = []
        with patch.dict(sys.modules, {
            "api": api, "api.launcher": launcher,
        }):
            self.assertEqual(main.main(["web"]), 0)
        web_main.assert_called_once_with()

    def test_database_migration_dispatch_is_lazy_and_forwards_flags(self) -> None:
        migration_main = Mock(return_value=3)
        migrations = _module("core.postgres_migrations", main=migration_main)
        core = _module("core")
        core.__path__ = []
        with patch.dict(sys.modules, {
            "core": core,
            "core.postgres_migrations": migrations,
        }):
            self.assertEqual(main.main(["db-migrate", "--plan"]), 3)
        migration_main.assert_called_once_with(["--plan"])

    def test_other_arguments_are_delegated_to_cli(self) -> None:
        run_cli = Mock(return_value=4)
        cli = _module("yuki_cli", run_cli=run_cli)
        arguments = ["learning", "proposals", "list"]
        with patch.dict(sys.modules, {"yuki_cli": cli}):
            self.assertEqual(main.main(arguments), 4)
        run_cli.assert_called_once_with(arguments)

    def test_surface_commands_reject_extra_arguments_before_import(self) -> None:
        cases = (
            (["terminal", "unexpected"], "standby command"),
            (["desktop", "unexpected"], "desktop command"),
            (["web", "unexpected"], "web command"),
        )
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                stderr = io.StringIO()
                with redirect_stderr(stderr):
                    self.assertEqual(main.main(arguments), 2)
                self.assertIn(expected, stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
