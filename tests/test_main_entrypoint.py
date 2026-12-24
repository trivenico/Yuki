"""Regression tests for the canonical Yuki entry-point dispatch."""
from __future__ import annotations

import contextlib
import io
import unittest
from unittest.mock import patch

import main


class MainEntrypointTests(unittest.TestCase):
    def test_web_dispatches_to_authenticated_api_launcher(self):
        with patch("api.launcher.main", return_value=0) as run_web:
            self.assertEqual(main.main(["web"]), 0)
        run_web.assert_called_once_with()

    def test_web_propagates_launcher_exit_status(self):
        with patch("api.launcher.main", return_value=3):
            self.assertEqual(main.main(["web"]), 3)

    def test_web_rejects_extra_arguments_before_importing_launcher(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(main.main(["web", "--public"]), 2)
        self.assertIn("does not accept additional arguments", stderr.getvalue())

    def test_desktop_dispatch_remains_lazy_and_explicit(self):
        with patch("ui.desktop.launch.run", return_value=0) as run_desktop:
            self.assertEqual(main.main(["desktop"]), 0)
        run_desktop.assert_called_once_with()

    def test_desktop_rejects_extra_arguments(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(main.main(["desktop", "--unsafe"]), 2)
        self.assertIn("does not accept additional arguments", stderr.getvalue())

    def test_terminal_alias_dispatches_to_integrated_terminal(self):
        with patch("integrated_terminal.main") as run_terminal:
            self.assertEqual(main.main(["terminal"]), 0)
        run_terminal.assert_called_once_with()

    def test_standby_alias_dispatches_to_integrated_terminal(self):
        with patch("integrated_terminal.main") as run_terminal:
            self.assertEqual(main.main(["standby"]), 0)
        run_terminal.assert_called_once_with()

    def test_standby_rejects_extra_arguments(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(main.main(["standby", "--unsafe"]), 2)
        self.assertIn("does not accept additional arguments", stderr.getvalue())

    def test_no_arguments_start_the_integrated_terminal(self):
        with patch("integrated_terminal.main") as run_terminal:
            self.assertEqual(main.main([]), 0)
        run_terminal.assert_called_once_with()

    def test_other_commands_remain_cli_dispatched(self):
        with patch("yuki_cli.run_cli", return_value=0) as run_cli:
            self.assertEqual(main.main(["doctor"]), 0)
        run_cli.assert_called_once_with(["doctor"])


if __name__ == "__main__":
    unittest.main()
