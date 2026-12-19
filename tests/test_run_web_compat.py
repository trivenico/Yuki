import unittest
from unittest.mock import patch

from scripts import run_web


class LegacyWebLauncherCompatibilityTests(unittest.TestCase):
    def test_create_app_delegates_to_canonical_api_launcher(self):
        expected = object()
        with patch("api.launcher.create_app", return_value=expected) as factory:
            self.assertIs(run_web.create_app(), expected)
        factory.assert_called_once_with()

    def test_main_delegates_to_canonical_api_launcher(self):
        with patch("api.launcher.main", return_value=0) as launcher:
            self.assertEqual(run_web.main(), 0)
        launcher.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
