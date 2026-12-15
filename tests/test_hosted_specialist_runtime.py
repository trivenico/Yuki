import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from automation.event_inbox import EventInboxStore
from providers.hybrid import HybridProvider


class StubProvider:
    def __init__(self, response="Stub specialist response."):
        self.response = response
        self.prompts = []

    def is_available(self):
        return True

    def generate(self, prompt):
        self.prompts.append(prompt)
        return self.response


class HostedSpecialistRuntimeTests(unittest.TestCase):
    def test_composes_catalog_handlers_and_governance_without_activating_or_running_workers(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = build_hosted_specialist_runtime(directory, SimpleNamespace(provider=StubProvider()))
            agents = runtime.coordinator.list_agents(actor_id="admin-user")
            self.assertEqual(len(agents), 104)
            self.assertEqual(len(runtime.activation_registry.handler_bindings), 104)
            self.assertEqual(runtime.manifest_store.list(limit=200), ())
            self.assertIsNone(runtime.activation_registry.resolve(agent_id="research"))
            self.assertEqual(runtime.health_store.snapshot(), ())
            self.assertEqual(runtime.deployment_supervisor.reconcile_all(limit=100), ())
            self.assertEqual(runtime.tool_audit_store.get_status()["entries"], 0)
            self.assertIsInstance(runtime.event_inbox_store, EventInboxStore)
            self.assertEqual(runtime.event_inbox_store.list(owner_id="admin"), ())

    def test_provider_switches_are_used_by_existing_specialist_handlers(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = SimpleNamespace(provider=StubProvider("provider-one"))
            runtime = build_hosted_specialist_runtime(directory, adapter)
            handler = runtime.activation_registry.handler_bindings["research"].handler
            self.assertEqual(handler("first request"), "provider-one")
            adapter.provider = StubProvider("provider-two")
            self.assertEqual(handler("second request"), "provider-two")

    def test_hosted_proxy_preserves_classified_local_only_specialist_routing(self):
        with tempfile.TemporaryDirectory() as directory:
            local = StubProvider("local specialist")
            cloud = StubProvider("cloud specialist")
            adapter = SimpleNamespace(provider=HybridProvider(
                local, cloud,
                cloud_tasks=("general", "research", "coding", "testing", "reporting"),
            ))
            runtime = build_hosted_specialist_runtime(directory, adapter)
            handler = runtime.activation_registry.handler_bindings["research"].handler

            self.assertEqual(handler("owner research material"), "local specialist")
            self.assertEqual(len(local.prompts), 1)
            self.assertEqual(cloud.prompts, [])


    def test_hosted_task_runtime_denies_execution_until_separate_service_is_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = build_hosted_specialist_runtime(directory, SimpleNamespace(provider=StubProvider()))
            with self.assertRaises(PermissionError):
                runtime.task_runtime.enqueue(
                    actor_id="admin-user",
                    idempotency_key="hosted-denied-task",
                    name="agent-research-test",
                    steps=[{
                        "name": "research", "action": "emit",
                        "argument": "test", "requires_approval": True,
                    }],
                )


if __name__ == "__main__":
    unittest.main()
