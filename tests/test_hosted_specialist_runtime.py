import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from automation.event_inbox import EventInboxStore


class StubProvider:
    def __init__(self):
        self.prompts = []

    def is_available(self):
        return True

    def generate(self, prompt):
        self.prompts.append(prompt)
        return "Stub specialist response."


class StubHealth:
    def __init__(self):
        self.outcomes = []

    def snapshot(self):
        return [{
            "provider_id": "stub",
            "available": True,
            "probe_fresh": True,
        }]

    def record_outcome(self, **kwargs):
        self.outcomes.append(kwargs)


class HostedSpecialistRuntimeTests(unittest.TestCase):
    def test_composes_governance_without_starting_workers_or_authorizing_tasks(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = StubProvider()
            health = StubHealth()
            provider_runtime = SimpleNamespace(
                adapter=object(),
                health_store=health,
                manager=SimpleNamespace(current_selection=lambda: ("stub", provider)),
            )
            runtime = build_hosted_specialist_runtime(directory, provider_runtime)
            agents = runtime.coordinator.list_agents(actor_id="admin-user")
            self.assertEqual(len(agents), 104)
            self.assertEqual(len(runtime.activation_registry.handler_bindings), 104)
            self.assertEqual(runtime.manifest_store.list(), ())
            self.assertEqual(runtime.health_store.snapshot(), ())
            self.assertEqual(runtime.deployment_supervisor.reconcile_all(), ())
            self.assertEqual(runtime.tool_audit_store.get_status()["entries"], 0)
            self.assertIsInstance(runtime.event_inbox_store, EventInboxStore)
            with self.assertRaises(PermissionError):
                runtime.task_runtime.enqueue(
                    actor_id="admin-user", idempotency_key="blocked-task",
                    name="research", steps=[{
                        "name": "emit", "action": "emit", "argument": "hello",
                        "requires_approval": False,
                    }],
                )

    def test_activation_resolves_only_host_handler_after_fresh_provider_health(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = StubProvider()
            health = StubHealth()
            provider_runtime = SimpleNamespace(
                adapter=object(),
                health_store=health,
                manager=SimpleNamespace(current_selection=lambda: ("stub", provider)),
            )
            runtime = build_hosted_specialist_runtime(directory, provider_runtime)
            submitted = runtime.manifest_store.submit(owner_id="owner", manifest={
                "agent_id": "research", "name": "Research", "version": "1.0.0",
                "capabilities": ["research"], "action": "emit", "permissions": [],
            })
            approved = runtime.manifest_store.review(
                reviewer_id="admin", agent_id="research", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            runtime.activation_registry.activate(
                actor_id="admin", agent_id="research", version="1.0.0",
                expected_digest=approved["digest"],
            )
            binding = runtime.activation_registry.resolve(agent_id="research")
            self.assertIsNotNone(binding)
            self.assertEqual(binding.handler("hello"), "Stub specialist response.")
            self.assertEqual(len(provider.prompts), 1)
            self.assertEqual(len(health.outcomes), 1)


if __name__ == "__main__":
    unittest.main()
