import os
import unittest
from unittest.mock import patch

from api import launcher
from scripts import run_web


class _Provider:
    def generate_chat(self, *, messages, tools, tool_choice="auto"):
        return {"text": "test response", "tool_calls": {"tool_calls": []}}

    def generate_chat_stream(self, *, messages, tools, tool_choice="auto"):
        yield {"type": "text_delta", "text": "test response"}


class WebLauncherTests(unittest.TestCase):
    def test_legacy_launcher_delegates_to_canonical_app_builder(self):
        expected = object()
        with patch.object(launcher, "create_app", return_value=expected) as build:
            self.assertIs(run_web.create_app(), expected)
        build.assert_called_once_with()

    def test_public_binding_requires_trusted_production_security(self):
        with patch.dict(os.environ, {
            "YUKI_WEB_HOST": "0.0.0.0",
            "YUKI_WEB_ALLOW_PUBLIC_BIND": "true",
            "YUKI_ENVIRONMENT": "production",
        }):
            with self.assertRaisesRegex(RuntimeError, "trusted_central_security_bootstrap"):
                run_web.create_app()


if __name__ == "__main__":
    unittest.main()
