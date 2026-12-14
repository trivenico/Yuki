"""Regression tests for the canonical lazy Yuki launcher.

The launcher must dispatch to the existing CLI/terminal surfaces without
constructing providers, desktop widgets, API servers, or worker processes.
"""
from __future__ import annotations

import unittest
from types import ModuleType
from unittest.mock import patch

import main


class MainDispatchTests(unittest.TestCase):
    def test_explicit_arguments_dispatch_to_cli_and_return_its_status(self):
        calls = []
        cli = ModuleType("yuki_cli")
        cli.run_cli = lambda argv: calls.append(list(argv)) or 7

        with patch.dict("sys.modules", {"yuki_cli": cli}):
            result = main.main(["doctor", "--strict"])

        self.assertEqual(result, 7)
        self.assertEqual(calls, [["doctor", "--strict"]])

    def test_no_arguments_dispatch_to_integrated_terminal(self):
        calls = []
        terminal = ModuleType("integrated_terminal")
        terminal.main = lambda: calls.append("started")

        with patch.dict("sys.modules", {"integrated_terminal": terminal}):
            result = main.main([])

        self.assertEqual(result, 0)
        self.assertEqual(calls, ["started"])

    def test_explicit_empty_sequence_does_not_read_process_arguments(self):
        calls = []
        terminal = ModuleType("integrated_terminal")
        terminal.main = lambda: calls.append("started")

        with patch("main.sys.argv", ["yuki", "doctor"]):
            with patch.dict("sys.modules", {"integrated_terminal": terminal}):
                result = main.main(())

        self.assertEqual(result, 0)
        self.assertEqual(calls, ["started"])


if __name__ == "__main__":
    unittest.main()
