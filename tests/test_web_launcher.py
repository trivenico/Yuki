import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from api.runtime import ConversationRuntime
from core.auth import SingleOwnerAuthService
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
            self.assertIsInstance(app.app.auth, SingleOwnerAuthService)
            self.assertTrue(callable(app.app.provider_selector))
            self.assertTrue(callable(app.app.provider_catalog))
            self.assertIsNone(app.app.agent_coordinator)
            self.assertIsNone(app.app.mission_proposals)
            self.assertIsNone(app.app.mission_materializer)
            self.assertIsNone(app.app.delegation_loop)
            self.assertIsNone(app.app.mission_runtime.worker_supervisor if app.app.mission_runtime else None)
            app.close()


    def test_repeated_owner_bootstrap_environment_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {
                "YUKI_BOOTSTRAP_OWNER_USERNAME": "single.owner",
                "YUKI_BOOTSTRAP_OWNER_PASSWORD": "A sufficiently long owner password 8!",
            }
            with patch.dict("os.environ", environment), patch.object(
                run_web, "load_config", return_value={
                    "workspace": directory, "storage_backend": "sqlite",
                    "provider": "openai",
                }
            ), patch.object(run_web, "create_provider", return_value=_Provider()):
                first = run_web.create_app()
                second = run_web.create_app()
            first.close()
            second.close()

    def test_mission_runtime_is_opt_in_and_worker_remains_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            environment = {
                "YUKI_BOOTSTRAP_OWNER_USERNAME": "single.owner",
                "YUKI_BOOTSTRAP_OWNER_PASSWORD": "A sufficiently long owner password 8!",
                "YUKI_MISSION_RUNTIME_ENABLED": "true",
            }
            with patch.dict("os.environ", environment), patch.object(
                run_web, "load_config", return_value={
                    "workspace": directory, "storage_backend": "sqlite",
                    "provider": "openai",
                }
            ), patch.object(run_web, "create_provider", return_value=_Provider()):
                app = run_web.create_app()
            self.assertIsNotNone(app.app.agent_coordinator)
            self.assertIsNotNone(app.app.mission_proposals)
            self.assertIsNotNone(app.app.mission_materializer)
            self.assertIsNone(app.app.delegation_loop)
            self.assertIsNone(app.app.mission_runtime.worker_supervisor)
            self.assertIsNone(app.app.mission_runtime.worker)
            self.assertTrue((Path(directory) / "missions.sqlite3").exists())
            app.close()

    def test_mission_runtime_requires_a_bootstrapped_single_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict("os.environ", {"YUKI_MISSION_RUNTIME_ENABLED": "true"}, clear=False), patch.object(
                run_web, "load_config", return_value={
                    "workspace": directory, "storage_backend": "sqlite",
                    "provider": "openai",
                }
            ), patch.object(run_web, "create_provider", return_value=_Provider()):
                with self.assertRaisesRegex(RuntimeError, "exactly one bootstrapped owner"):
                    run_web.create_app()

    def test_default_tool_policy_denies_all_tools(self):
        self.assertFalse(run_web.DenyAllTools.authorize_tool("anything"))


if __name__ == "__main__":
    unittest.main()
