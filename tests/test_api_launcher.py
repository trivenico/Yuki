import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from api import launcher


class ApiLauncherTests(unittest.TestCase):
    def test_create_app_closes_provider_if_manager_construction_fails(self):
        import tempfile
        class Provider:
            def __init__(self):
                self.close_count = 0
            def close(self):
                self.close_count += 1

        provider = Provider()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            launcher, "load_config", return_value={"workspace": directory}
        ), patch.object(launcher, "BuiltInAuthService", return_value=object()), patch.object(
            launcher, "create_provider", return_value=provider
        ), patch.object(
            launcher, "ProviderRuntimeManager", side_effect=RuntimeError("manager failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "manager failed"):
                launcher.create_app()
        self.assertEqual(provider.close_count, 1)

    def test_create_app_closes_manager_if_api_composition_fails(self):
        import tempfile
        class Provider:
            def close(self):
                pass
        class Manager:
            def __init__(self, *args, **kwargs):
                self.close_count = 0
            def close(self):
                self.close_count += 1

        managers = []
        def make_manager(*args, **kwargs):
            manager = Manager(*args, **kwargs)
            managers.append(manager)
            return manager

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(
                launcher, "load_config", return_value={"workspace": directory}
            ), patch.object(launcher, "BuiltInAuthService", return_value=object()), patch.object(
                launcher, "create_provider", return_value=Provider()
            ), patch.object(launcher, "ProviderRuntimeManager", side_effect=make_manager), patch.object(
                launcher, "DevicePairingService", return_value=object()
            ), patch.object(launcher, "InferenceJobService", return_value=object()), patch.object(
                launcher, "SQLiteIncomeOpportunityStore", return_value=object()
            ), patch.object(
                launcher, "build_conversation_runtime", side_effect=RuntimeError("API failed")
            ):
                with self.assertRaisesRegex(RuntimeError, "API failed"):
                    launcher.create_app()
        self.assertEqual(len(managers), 1)
        self.assertEqual(managers[0].close_count, 1)

    def test_create_app_wires_persistent_owner_memory_with_consent_off_by_default(self):
        import tempfile
        from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory

        class Provider:
            def generate_chat(self, **kwargs):
                return {"text": "ready", "tool_calls": {"tool_calls": []}}
            def close(self):
                pass

        class Manager:
            def __init__(self, *args, **kwargs):
                pass
            def catalog(self):
                return []
            def select(self, name):
                return {"name": name}
            def close(self):
                pass

        captured = {}
        def build_runtime(*args, **kwargs):
            captured.update(kwargs)
            return object()

        with tempfile.TemporaryDirectory() as directory, patch.object(
            launcher, "load_config", return_value={"workspace": directory}
        ), patch.object(
            launcher, "BuiltInAuthService", return_value=object()
        ), patch.object(
            launcher, "create_provider", return_value=Provider()
        ), patch.object(
            launcher, "ProviderRuntimeManager", side_effect=Manager
        ), patch.object(
            launcher, "DevicePairingService", return_value=object()
        ), patch.object(
            launcher, "InferenceJobService", return_value=object()
        ), patch.object(
            launcher, "SQLiteIncomeOpportunityStore", return_value=object()
        ), patch.object(
            launcher, "build_conversation_runtime", side_effect=build_runtime
        ):
            launcher.create_app()

        consent = captured["memory_consent_store"]
        memory_factory = captured["memory_for_owner"]
        self.assertIsInstance(consent, MemoryConsentStore)
        self.assertIsInstance(memory_factory, OwnerMemoryContextFactory)
        self.assertFalse(consent.is_enabled("first-owner"))
        self.assertFalse(consent.is_enabled("second-owner"))
        self.assertTrue(memory_factory("first-owner").context_enabled is False)

    def test_default_bind_is_loopback_and_uses_configured_port(self):
        app = object()
        run = Mock()
        with patch.dict(os.environ, {}, clear=True), patch.object(
            launcher, "create_app", return_value=app
        ), patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}):
            self.assertEqual(launcher.main(), 0)
        run.assert_called_once_with(app, host="127.0.0.1", port=8000, lifespan="on")

    def test_public_bind_requires_explicit_reverse_proxy_opt_in(self):
        run = Mock()
        environment = {
            "YUKI_WEB_HOST": "0.0.0.0",
            "YUKI_WEB_PORT": "8000",
        }
        with patch.dict(os.environ, environment, clear=True), patch.object(
            launcher, "create_app"
        ) as create_app, patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}):
            with self.assertRaisesRegex(SystemExit, "Public binding is disabled"):
                launcher.main()
        create_app.assert_not_called()
        run.assert_not_called()

    def test_invalid_port_is_rejected_before_application_startup(self):
        run = Mock()
        environment = {"YUKI_WEB_PORT": "not-a-port"}
        with patch.dict(os.environ, environment, clear=True), patch.object(
            launcher, "create_app"
        ) as create_app, patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}):
            with self.assertRaisesRegex(SystemExit, "YUKI_WEB_PORT must be an integer"):
                launcher.main()
        create_app.assert_not_called()
        run.assert_not_called()

    def test_public_bind_can_only_be_enabled_explicitly(self):
        app = object()
        run = Mock()
        environment = {
            "YUKI_WEB_HOST": "0.0.0.0",
            "YUKI_WEB_PORT": "8443",
            "YUKI_WEB_ALLOW_PUBLIC_BIND": "true",
        }
        with patch.dict(os.environ, environment, clear=True), patch.object(
            launcher, "create_app", return_value=app
        ), patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}):
            self.assertEqual(launcher.main(), 0)
        run.assert_called_once_with(app, host="0.0.0.0", port=8443, lifespan="on")


if __name__ == "__main__":
    unittest.main()
