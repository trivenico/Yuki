import tempfile
import unittest
from pathlib import Path

from automation.agent_catalog import AgentManifestStore
from automation.provider_health import ProviderHealthStore
from automation.hosted_agent_activation import build_hosted_agent_activation_registry


class StubProvider:
    def __init__(self, response):
        self.response = response
        self.prompts = []

    def is_available(self):
        return True

    def generate(self, prompt):
        self.prompts.append(prompt)
        return self.response


class HostedAgentActivationTests(unittest.TestCase):
    def test_builds_all_trusted_bindings_without_activating_any_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = AgentManifestStore(str(Path(directory) / "manifests.sqlite3"))
            provider = StubProvider("ready")
            manager = type("Manager", (), {"current_provider": lambda self: provider})()
            registry = build_hosted_agent_activation_registry(
                directory, provider_manager=manager, manifest_store=catalog,
            )

            self.assertEqual(len(registry.handler_bindings), 104)
            self.assertIsNone(registry.resolve(agent_id="research"))
            self.assertIsNone(registry.resolve(agent_id="yuki_market_research"))
            self.assertEqual(registry.audit(agent_id="research"), ())

    def test_health_wrapped_activation_handlers_record_provider_outcomes(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = AgentManifestStore(str(Path(directory) / "manifests.sqlite3"))
            provider = StubProvider("ready")
            manager = type("Manager", (), {"current_provider": lambda self: provider})()
            health = ProviderHealthStore(str(Path(directory) / "provider-health.sqlite3"))
            registry = build_hosted_agent_activation_registry(
                directory, provider_manager=manager, manifest_store=catalog,
                provider_health_store=health,
            )
            handler = registry.handler_bindings["research"].handler
            self.assertEqual(handler("health check"), "ready")
            self.assertTrue(health.snapshot())

    def test_handlers_resolve_the_current_selected_provider_per_invocation(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = AgentManifestStore(str(Path(directory) / "manifests.sqlite3"))
            first = StubProvider("provider-one")
            second = StubProvider("provider-two")

            class Manager:
                selected = first

                def current_provider(self):
                    return self.selected

            manager = Manager()
            registry = build_hosted_agent_activation_registry(
                directory, provider_manager=manager, manifest_store=catalog,
            )
            handler = registry.handler_bindings["yuki_market_research"].handler

            self.assertEqual(handler("Estimate demand"), "provider-one")
            manager.selected = second
            self.assertEqual(handler("Estimate demand again"), "provider-two")
            self.assertIn("Market sizing", first.prompts[0])

    def test_manifest_store_identity_is_required(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = type("Manager", (), {
                "current_provider": lambda self: StubProvider("ready"),
            })()
            with self.assertRaisesRegex(TypeError, "manifest_store"):
                build_hosted_agent_activation_registry(
                    directory, provider_manager=manager, manifest_store=object(),
                )

    def test_selected_provider_contract_is_checked_at_use_time(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = AgentManifestStore(str(Path(directory) / "manifests.sqlite3"))
            manager = type("Manager", (), {
                "current_provider": lambda self: object(),
            })()
            registry = build_hosted_agent_activation_registry(
                directory, provider_manager=manager, manifest_store=catalog,
            )
            with self.assertRaisesRegex(RuntimeError, "selected_provider_contract_invalid"):
                registry.handler_bindings["research"].handler("hello")


if __name__ == "__main__":
    unittest.main()
