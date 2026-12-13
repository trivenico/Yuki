import sys
import types
import unittest
from unittest.mock import Mock, patch

import main


class CanonicalMainEntrypointTests(unittest.TestCase):
    def test_explicit_commands_dispatch_through_packaged_cli(self):
        run_cli = Mock(return_value=7)
        fake_cli = types.ModuleType("yuki_cli")
        fake_cli.run_cli = run_cli
        with patch.dict(sys.modules, {"yuki_cli": fake_cli}):
            result = main.main(["doctor"])
        self.assertEqual(result, 7)
        run_cli.assert_called_once_with(["doctor"])

    def test_no_arguments_lazily_starts_integrated_terminal(self):
        terminal_main = Mock()
        fake_terminal = types.ModuleType("integrated_terminal")
        fake_terminal.main = terminal_main
        with patch.dict(sys.modules, {"integrated_terminal": fake_terminal}):
            result = main.main([])
        self.assertEqual(result, 0)
        terminal_main.assert_called_once_with()

    def test_explicit_commands_do_not_import_terminal(self):
        run_cli = Mock(return_value=0)
        fake_cli = types.ModuleType("yuki_cli")
        fake_cli.run_cli = run_cli
        fake_terminal = types.ModuleType("integrated_terminal")
        fake_terminal.main = Mock()
        with patch.dict(sys.modules, {
            "yuki_cli": fake_cli,
            "integrated_terminal": fake_terminal,
        }):
            main.main(["desktop"])
        fake_terminal.main.assert_not_called()

    def test_main_returns_integer_cli_status(self):
        fake_cli = types.ModuleType("yuki_cli")
        fake_cli.run_cli = Mock(return_value="3")
        with patch.dict(sys.modules, {"yuki_cli": fake_cli}):
            self.assertEqual(main.main(["provider-status"]), 3)


if __name__ == "__main__":
    unittest.main()
