import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.provider_application_runtime import DenyAllTools
from scripts import run_web
from api import launcher


class _Provider:
    def generate_chat(self, *, messages, tools, tool_choice="auto"):
        return {"text": "test response", "tool_calls": {"tool_calls": []}}

    def generate_chat_stream(self, *, messages, tools, tool_choice="auto"):
        yield {"type": "text_delta", "text": "test response"}


class WebLauncherTests(unittest.TestCase):
    def test_create_app_delegates_to_canonical_launcher(self):
        sentinel = object()
        with patch.object(launcher, "create_app", return_value=sentinel) as build:
            self.assertIs(run_web.create_app(), sentinel)
        build.assert_called_once_with()

    def test_default_tool_policy_denies_all_tools(self):
        self.assertFalse(DenyAllTools.authorize_tool("anything"))


if __name__ == "__main__":
    unittest.main()
