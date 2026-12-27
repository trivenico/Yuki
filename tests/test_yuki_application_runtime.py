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
from core.yuki_application_runtime import build_yuki_application_runtime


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

            runtime = build_yuki_application_runtime(
                {"workspace": str(Path(directory) / "workspace"), "max_agent_steps": 3},
                brain_runtime_factory=lambda config, workspace: brain,
                memory_service_factory=lambda config, owner_id: memory,
            )
            try:
                self.assertTrue(runtime.owner_id.startswith("local-"))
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
            from core.conversation_service import ConversationService
            from core.agent_execution_loop import AgentExecutionLoop
            from core.guarded_tool_runtime import GuardedToolRuntime
            from core.structured_tool_protocol import StructuredToolProtocol

            class Deny:
                def authorize_tool(self, name):
                    return False

            loop = AgentExecutionLoop(
                lambda **kwargs: {"text": "ok", "tool_calls": {"tool_calls": []}},
                StructuredToolProtocol(GuardedToolRuntime({}, Deny())),
            )
            conversation = ConversationApplicationRuntime(
                conversations=ConversationService(store, loop),
                store=store,
                owner_id=owner_id,
            )
            memory = make_memory_service(directory)
            runtime = build_yuki_application_runtime(
                {"workspace": str(Path(directory) / "workspace")},
                brain_runtime_factory=lambda config, workspace: brain,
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
                    brain_runtime_factory=lambda config, workspace: brain,
                    memory_service_factory=fail_memory,
                )
            self.assertEqual(events, ["provider"])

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
