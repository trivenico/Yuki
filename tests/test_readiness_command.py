"""Regression tests for the lightweight canonical launcher."""
import unittest
from unittest.mock import patch

import main


class CanonicalLauncherTests(unittest.TestCase):
    def test_explicit_command_is_delegated_to_cli(self):
        with patch("yuki_cli.run_cli", return_value=7) as dispatch:
            self.assertEqual(main.main(["doctor"]), 7)
        dispatch.assert_called_once_with(["doctor"])

    def test_no_arguments_start_the_integrated_terminal(self):
        with patch("integrated_terminal.main") as terminal:
            self.assertEqual(main.main([]), 0)
        terminal.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
