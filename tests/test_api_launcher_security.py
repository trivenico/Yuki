import os
import unittest
from unittest.mock import patch

from api.launcher import create_app


class ProductionWebLauncherSecurityTests(unittest.TestCase):
    def test_production_environment_requires_host_security_before_loading_config(self):
        with patch.dict(os.environ, {"YUKI_ENVIRONMENT": "production"}, clear=True):
            with patch("api.launcher.load_config") as load_config:
                with self.assertRaisesRegex(
                    RuntimeError, "production_web_requires_trusted_central_security_bootstrap"
                ):
                    create_app()
                load_config.assert_not_called()

    def test_public_bind_flag_requires_host_security_before_loading_config(self):
        with patch.dict(os.environ, {"YUKI_WEB_ALLOW_PUBLIC_BIND": "true"}, clear=True):
            with patch("api.launcher.load_config") as load_config:
                with self.assertRaisesRegex(
                    RuntimeError, "production_web_requires_trusted_central_security_bootstrap"
                ):
                    create_app()
                load_config.assert_not_called()

    def test_non_loopback_host_requires_host_security_before_loading_config(self):
        with patch.dict(os.environ, {"YUKI_WEB_HOST": "0.0.0.0"}, clear=True):
            with patch("api.launcher.load_config") as load_config:
                with self.assertRaisesRegex(
                    RuntimeError, "production_web_requires_trusted_central_security_bootstrap"
                ):
                    create_app()
                load_config.assert_not_called()


if __name__ == "__main__":
    unittest.main()
