import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from automation.provider_health import ProviderHealthStore
from core.provider_application_runtime import (
    ProviderApplicationRuntime,
    build_provider_application_runtime,
)


class ProviderApplicationRuntimeTests(unittest.TestCase):
    def test_factory_builds_bounded_tool_denied_loop_and_manager(self):
        provider = Mock()
        manager = Mock()
        manager.config = {"provider": "test"}
        adapter = Mock(provider=provider, stream_model=Mock())
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.provider_application_runtime.create_provider", return_value=provider
        ), patch(
            "core.provider_application_runtime.ProviderAgentAdapter", return_value=adapter
        ), patch(
            "core.provider_application_runtime.ProviderRuntimeManager", return_value=manager
        ):
            runtime = build_provider_application_runtime(
                {"provider": "test"}, state_path=Path(directory) / "selection.json",
                environ={},
            )
        self.assertIsInstance(runtime, ProviderApplicationRuntime)
        self.assertIs(runtime.adapter, adapter)
        self.assertIs(runtime.agent_loop.model, adapter)
        self.assertEqual(runtime.agent_loop.max_model_turns, 8)
        self.assertEqual(runtime.agent_loop.max_tool_calls, 1)
        self.assertEqual(runtime.agent_loop.max_duration_seconds, 120)
        runtime.record_provider_probe(available=True)
        health = runtime.provider_health()
        self.assertEqual(health["provider_id"], "test")
        self.assertTrue(health["probe_fresh"])
        self.assertTrue(health["available"])
        runtime.close()
        manager.close.assert_called_once_with()
        provider.close.assert_called_once_with()

    def test_runtime_delegates_catalog_selection_and_close(self):
        manager = Mock()
        runtime = ProviderApplicationRuntime(manager, object(), object())
        self.assertEqual(runtime.catalog(), manager.catalog.return_value)
        self.assertEqual(runtime.select("openai"), manager.select.return_value)
        runtime.close()
        runtime.close()
        manager.close.assert_called_once_with()
        self.assertTrue(runtime.closed)
        with self.assertRaisesRegex(RuntimeError, "provider_application_runtime_closed"):
            runtime.catalog()

    def test_provider_switch_invalidates_previous_health_probe_until_retested(self):
        with tempfile.TemporaryDirectory() as directory:
            health = ProviderHealthStore(str(Path(directory) / "provider-health.sqlite3"))
            health.record_probe(provider_id="ollama", available=True)
            manager = Mock()
            manager.config = {"provider": "ollama"}
            def select(name):
                manager.config["provider"] = name
                return {"name": name}
            manager.select.side_effect = select
            runtime = ProviderApplicationRuntime(
                manager, object(), object(), health_store=health,
            )
            runtime.select("openai")
            self.assertFalse(health.provider_available("openai"))
            runtime.record_provider_probe(available=True)
            self.assertTrue(health.provider_available("openai"))
            runtime.close()
    def test_manager_construction_failure_closes_initial_provider(self):
        provider = Mock()
        adapter = SimpleNamespace(provider=provider, stream_model=Mock())
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.provider_application_runtime.create_provider", return_value=provider
        ), patch(
            "core.provider_application_runtime.ProviderAgentAdapter", return_value=adapter
        ), patch(
            "core.provider_application_runtime.ProviderRuntimeManager",
            side_effect=RuntimeError("manager startup failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "manager startup failed"):
                build_provider_application_runtime(
                    {"provider": "test"}, state_path=Path(directory) / "selection.json",
                    environ={},
                )
        provider.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
