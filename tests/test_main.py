"""Contract tests for the canonical, lightweight Yuki launcher."""
from __future__ import annotations

import sys
import types
import unittest
from unittest.mock import patch

import main


class CanonicalLauncherTests(unittest.TestCase):
    def test_explicit_commands_dispatch_to_cli_without_starting_terminal(self):
        calls = []
        cli_module = types.ModuleType("yuki_cli")
        cli_module.run_cli = lambda arguments: calls.append(list(arguments)) or 7

        with patch.dict(sys.modules, {"yuki_cli": cli_module}):
            result = main.main(["knowledge", "verify"])

        self.assertEqual(result, 7)
        self.assertEqual(calls, [["knowledge", "verify"]])

    def test_empty_arguments_start_integrated_terminal(self):
        calls = []
        terminal_module = types.ModuleType("integrated_terminal")
        terminal_module.main = lambda: calls.append("started")

        with patch.dict(sys.modules, {"integrated_terminal": terminal_module}):
            result = main.main([])

        self.assertEqual(result, 0)
        self.assertEqual(calls, ["started"])

    def test_explicit_argv_does_not_depend_on_process_argv(self):
        calls = []
        cli_module = types.ModuleType("yuki_cli")
        cli_module.run_cli = lambda arguments: calls.append(list(arguments)) or 0

        with patch.object(sys, "argv", ["main.py", "desktop"]):
            with patch.dict(sys.modules, {"yuki_cli": cli_module}):
                result = main.main(["doctor", "--strict"])

        self.assertEqual(result, 0)
        self.assertEqual(calls, [["doctor", "--strict"]])

    def test_cli_dispatch_does_not_import_interactive_terminal(self):
        cli_module = types.ModuleType("yuki_cli")
        cli_module.run_cli = lambda arguments: 0

        with patch.dict(sys.modules, {"yuki_cli": cli_module}):
            with patch.dict(sys.modules, {"integrated_terminal": None}):
                self.assertEqual(main.main(["knowledge", "status"]), 0)


if __name__ == "__main__":
    unittest.main()
