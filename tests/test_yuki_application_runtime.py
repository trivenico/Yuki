import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from companion.memory import MemoryConsentStore
from core.brain_runtime import BrainRuntime
from core.conversation_application_runtime import ConversationApplicationRuntime
from core.local_brain_application_runtime import LocalBrainApplicationRuntime
from core.owner_memory_service import OwnerMemoryService
from automation.local_worker_runtime import LocalWorkerRuntime
from core.authorization import Principal
from core.yuki_application_runtime import (
    build_yuki_application_runtime,
    handle_local_memory_command,
)


class FakeProvider:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def generate_chat(self, *, messages, tools, tool_choice):
        self.calls += 1
        return {"text": self.text, "tool_calls": {"tool_calls": []}}


def make_brain_runtime(manager, events=None):
    events = events if events is not None else []
    workers = LocalWorkerRuntime(
        runtime=object(),
        supervisor=object(),
        coordinator=SimpleNamespace(submit=Mock(), advance=Mock(), get_plan=Mock()),
        operator_actor_id="local-operator",
        approval_session_id="approval-session",
        learning_service=object(),
        agent_health_store=object(),
        provider_health_store=object(),
        activation_registry=None,
        learning_reconciliation_worker=SimpleNamespace(close=lambda: None),
        learning_reconciliation_supervisor=SimpleNamespace(stop=lambda **kwargs: None),
        recurring_automation_store=object(),
    )
    provider_runtime = SimpleNamespace(
        manager=manager,
        closed=False,
        close=lambda: events.append("provider"),
    )
    brain = BrainRuntime(Mock(), workers)
    return LocalBrainApplicationRuntime(provider_runtime, workers, brain)


def make_memory_service(root):
    return OwnerMemoryService(
        Path(root) / "owner-memory",
        MemoryConsentStore(Path(root) / "memory-consent.json"),
    )


class YukiApplicationRuntimeTests(unittest.TestCase):
    def test_composes_brain_and_persistent_conversation_with_one_dynamic_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            first = FakeProvider("first provider")
            second = FakeProvider("second provider")
            manager = Mock()
            manager.current_provider.side_effect = [first, second]
            brain = make_brain_runtime(manager)
            memory = make_memory_service(directory)

            observed_brain_kwargs = {}

            def brain_factory(config, *, workspace, **kwargs):
                observed_brain_kwargs.update(kwargs)
                return brain

            runtime = build_yuki_application_runtime(
                {"workspace": str(Path(directory) / "workspace"), "max_agent_steps": 3},
                brain_runtime_factory=brain_factory,
                memory_service_factory=lambda config, owner_id: memory,
            )
            try:
                self.assertTrue(runtime.owner_id.startswith("local-"))
                self.assertEqual(observed_brain_kwargs["owner_actor_id"], runtime.owner_id)
                self.assertIs(runtime.brain, brain.brain)
                self.assertIs(runtime.workers, brain.workers)
                self.assertIs(runtime.memory_service, memory)
                self.assertEqual(runtime.agent_loop.run("hello", tools=[]).text, "first provider")
                self.assertEqual(runtime.agent_loop.run("hello again", tools=[]).text, "second provider")
                self.assertEqual(first.calls, 1)
                self.assertEqual(second.calls, 1)
                self.assertEqual(manager.current_provider.call_count, 2)
                self.assertIsNotNone(runtime.conversations.memory_for_owner(runtime.owner_id))
            finally:
                runtime.close()
            self.assertTrue(runtime.closed)

    def test_conversation_store_closes_before_brain_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []
            provider = FakeProvider("ok")
            manager = SimpleNamespace(current_provider=lambda: provider)
            brain = make_brain_runtime(manager, events)

            class Store:
                def close(self):
                    events.append("conversation")

            store = Store()
            owner_id = "local-test-owner"
            conversation = ConversationApplicationRuntime(
                conversations=object(),
                store=store,
                owner_id=owner_id,
            )
            memory = make_memory_service(directory)
            runtime = build_yuki_application_runtime(
                {"workspace": str(Path(directory) / "workspace")},
                brain_runtime_factory=lambda config, workspace, **kwargs: brain,
                memory_service_factory=lambda config, owner: memory,
                conversation_runtime_factory=lambda *args, **kwargs: conversation,
            )
            runtime.close()
            self.assertEqual(events, ["conversation", "provider"])

    def test_memory_composition_failure_rolls_back_brain_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []
            manager = SimpleNamespace(current_provider=lambda: FakeProvider("ok"))
            brain = make_brain_runtime(manager, events)

            def fail_memory(config, owner_id):
                raise RuntimeError("memory startup failed")

            with self.assertRaisesRegex(RuntimeError, "memory startup failed"):
                build_yuki_application_runtime(
                    {"workspace": str(Path(directory) / "workspace")},
                    brain_runtime_factory=lambda config, workspace, **kwargs: brain,
                    memory_service_factory=fail_memory,
                )
            self.assertEqual(events, ["provider"])

    def test_application_runtime_forwards_only_injected_cloud_authorization_context(self):
        with tempfile.TemporaryDirectory() as directory:
            gateway = SimpleNamespace(require=Mock())
            principal = Principal(
                principal_id="local-owner",
                kind="human",
                permissions=frozenset({"provider:cloud_generate"}),
            )
            policy_revision = "policy-v1"
            manager = SimpleNamespace(current_provider=lambda: FakeProvider("local"))
            brain = make_brain_runtime(manager)
            observed = {}

            def brain_factory(config, *, workspace, **kwargs):
                observed.update(kwargs)
                return brain

            memory = make_memory_service(directory)
            runtime = build_yuki_application_runtime(
                {"workspace": str(Path(directory) / "workspace")},
                brain_runtime_factory=brain_factory,
                memory_service_factory=lambda config, owner_id: memory,
                cloud_authorization_gateway=gateway,
                cloud_principal=principal,
                cloud_policy_revision=policy_revision,
            )
            try:
                self.assertIs(observed["cloud_authorization_gateway"], gateway)
                self.assertIs(observed["cloud_principal"], principal)
                self.assertEqual(observed["cloud_policy_revision"], policy_revision)
            finally:
                runtime.close()

    def test_partial_cloud_authorization_context_fails_before_brain_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            started = []
            with self.assertRaisesRegex(TypeError, "gateway, principal and policy revision"):
                build_yuki_application_runtime(
                    {"workspace": directory},
                    brain_runtime_factory=lambda *args, **kwargs: started.append(True),
                    cloud_authorization_gateway=SimpleNamespace(require=Mock()),
                )
            self.assertEqual(started, [])

    def test_untrusted_principal_shape_is_rejected_before_brain_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            started = []
            with self.assertRaisesRegex(TypeError, "authenticated Principal"):
                build_yuki_application_runtime(
                    {"workspace": directory},
                    brain_runtime_factory=lambda *args, **kwargs: started.append(True),
                    cloud_authorization_gateway=SimpleNamespace(require=Mock()),
                    cloud_principal={"principal_id": "owner-from-config"},
                    cloud_policy_revision="policy-v1",
                )
            self.assertEqual(started, [])

    def test_cloud_authorization_context_is_not_read_from_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            observed = {}
            manager = SimpleNamespace(current_provider=lambda: FakeProvider("local"))
            brain = make_brain_runtime(manager)

            def brain_factory(config, *, workspace, **kwargs):
                observed.update(kwargs)
                return brain

            memory = make_memory_service(directory)
            runtime = build_yuki_application_runtime(
                {
                    "workspace": str(Path(directory) / "workspace"),
                    "cloud_authorization_gateway": object(),
                    "cloud_principal": {"principal_id": "untrusted"},
                    "cloud_policy_revision": "untrusted",
                },
                brain_runtime_factory=brain_factory,
                memory_service_factory=lambda config, owner_id: memory,
            )
            try:
                self.assertEqual(set(observed), {"owner_actor_id"})
                self.assertEqual(observed["owner_actor_id"], runtime.owner_id)
            finally:
                runtime.close()

    def test_memory_context_status_and_consent_commands_are_owner_scoped(self):
        calls = []
        class MemoryService:
            def status(self, owner):
                calls.append(("status", owner.user_id))
                return {"enabled": False}
            def set_enabled(self, owner, enabled):
                calls.append(("set_enabled", owner.user_id, enabled))
                return {"enabled": enabled}

        runtime = SimpleNamespace(
            owner_id="local-owner-123",
            memory_service=MemoryService(),
        )
        output = []
        self.assertTrue(handle_local_memory_command(
            runtime, "/memory context status", output_fn=output.append,
        ))
        self.assertTrue(handle_local_memory_command(
            runtime, "/memory context enable", input_fn=lambda _prompt: "no",
            output_fn=output.append,
        ))
        self.assertTrue(handle_local_memory_command(
            runtime, "/memory context enable", input_fn=lambda _prompt: "yes",
            output_fn=output.append,
        ))
        self.assertTrue(handle_local_memory_command(
            runtime, "/memory context disable", output_fn=output.append,
        ))
        self.assertEqual(calls, [
            ("status", "local-owner-123"),
            ("set_enabled", "local-owner-123", True),
            ("set_enabled", "local-owner-123", False),
        ])
        self.assertIn("disabled", output[0])
        self.assertIn("unchanged", output[1])
        self.assertIn("enabled", output[2])
        self.assertIn("retained", output[3])

    def test_memory_context_command_rejects_unknown_subcommands(self):
        runtime = SimpleNamespace(owner_id="local-owner", memory_service=Mock())
        output = []
        self.assertTrue(handle_local_memory_command(
            runtime, "/memory context erase", output_fn=output.append,
        ))
        runtime.memory_service.status.assert_not_called()
        runtime.memory_service.set_enabled.assert_not_called()
        self.assertIn("Usage:", output[0])

    def test_rejects_invalid_step_limit_before_starting_brain(self):
        with tempfile.TemporaryDirectory() as directory:
            started = []
            with self.assertRaisesRegex(ValueError, "max_agent_steps"):
                build_yuki_application_runtime(
                    {"workspace": directory, "max_agent_steps": True},
                    brain_runtime_factory=lambda *args, **kwargs: started.append(True),
                )
            self.assertEqual(started, [])


if __name__ == "__main__":
    unittest.main()
