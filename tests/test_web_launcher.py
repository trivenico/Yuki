"""The historical script entry point must delegate to the canonical web runtime."""
import unittest
from unittest.mock import patch

from api import launcher
from scripts import run_web


class WebLauncherTests(unittest.TestCase):
    def test_create_app_delegates_to_canonical_api_composition(self):
        app = object()
        with patch.object(launcher, "create_app", return_value=app) as create_app:
            self.assertIs(run_web.create_app(), app)
        create_app.assert_called_once_with()

    def test_main_delegates_bind_and_server_policy_to_canonical_launcher(self):
        with patch.object(launcher, "main", return_value=7) as main:
            self.assertEqual(run_web.main(), 7)
        main.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
