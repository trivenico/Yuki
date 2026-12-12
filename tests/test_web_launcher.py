import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from api.runtime import ConversationRuntime
from scripts import run_web


class _Provider:
    def generate_chat(self, *, messages, tools, tool_choice="auto"):
        return {"text": "test response", "tool_calls": {"tool_calls": []}}

    def generate_chat_stream(self, *, messages, tools, tool_choice="auto"):
        yield {"type": "text_delta", "text": "test response"}


class WebLauncherTests(unittest.TestCase):
    def test_create_app_composes_provider_auth_and_local_storage(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(run_web, "create_provider", return_value=_Provider()):
                app = run_web.create_app()
            self.assertIsInstance(app, ConversationRuntime)
            self.assertTrue((Path(directory) / "auth.sqlite3").exists())
            self.assertTrue(callable(app.app.provider_selector))
            self.assertTrue(callable(app.app.provider_catalog))
            app.close()

    def test_create_app_retries_retained_api_composition_cleanup(self):
        class _RetainedResource:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        resource = _RetainedResource()
        failure = RuntimeError("API composition failed")
        failure.yuki_cleanup_failures = (resource,)
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(run_web, "create_provider", return_value=_Provider()), patch.object(
                run_web, "build_conversation_runtime", side_effect=failure,
            ):
                with self.assertRaisesRegex(RuntimeError, "API composition failed") as raised:
                    run_web.create_app()
        self.assertEqual(resource.close_calls, 1)
        self.assertFalse(hasattr(raised.exception, "yuki_cleanup_failures"))

    def test_create_app_preserves_resources_when_cleanup_retry_fails(self):
        class _RetainedResource:
            def close(self):
                raise OSError("still unavailable")

        resource = _RetainedResource()
        failure = RuntimeError("API composition failed")
        failure.yuki_cleanup_failures = (resource,)
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(run_web, "create_provider", return_value=_Provider()), patch.object(
                run_web, "build_conversation_runtime", side_effect=failure,
            ):
                with self.assertRaisesRegex(RuntimeError, "API composition failed") as raised:
                    run_web.create_app()
        self.assertEqual(raised.exception.yuki_cleanup_failures, (resource,))

    def test_provider_manager_is_owned_by_conversation_runtime(self):
        class _CloseableProvider(_Provider):
            def __init__(self):
                self.close_calls = 0
            def close(self):
                self.close_calls += 1

        provider = _CloseableProvider()
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(run_web, "load_config", return_value={
                "workspace": directory, "storage_backend": "sqlite",
                "provider": "openai",
            }), patch.object(run_web, "create_provider", return_value=provider):
                app = run_web.create_app()
            app.close()
        self.assertEqual(provider.close_calls, 1)

    def test_default_tool_policy_denies_all_tools(self):
        self.assertFalse(run_web.DenyAllTools.authorize_tool("anything"))


if __name__ == "__main__":
    unittest.main()
