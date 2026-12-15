import tempfile
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_application_runtime import build_conversation_application_runtime
from core.conversation_store import ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol


class _NoTools:
    def authorize_tool(self, name):
        return False


def _agent_loop():
    def model(**kwargs):
        return {"text": "ok", "tool_calls": {"tool_calls": []}}
    return AgentExecutionLoop(model, StructuredToolProtocol(GuardedToolRuntime({}, _NoTools())))


class ConversationApplicationRuntimeTests(unittest.TestCase):
    def test_composes_service_and_shutdown_is_safe_to_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ConversationStore(Path(directory) / "conversations.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), owner_id="local-owner-123",
                store_factory=lambda config: store,
            )
            self.assertIs(runtime.store, store)
            self.assertEqual(runtime.owner_id, "local-owner-123")
            self.assertIsNotNone(runtime.conversations)
            runtime.close()
            runtime.close()
            # ConversationStore uses per-operation connections; closing the
            # application runtime must not invalidate subsequent store objects.
            reopened = ConversationStore(Path(directory) / "conversations.sqlite3")
            self.assertEqual(reopened.list_conversations(owner_id="local-owner-123"), [])

    def test_passes_owner_scoped_memory_factory_to_conversation_service(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ConversationStore(Path(directory) / "memory-runtime.sqlite3")
            memory_factory = lambda owner_id: None
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), owner_id="local-owner",
                store_factory=lambda config: store, memory_for_owner=memory_factory,
            )
            self.assertIs(runtime.conversations.memory_for_owner, memory_factory)
            runtime.close()

    def test_api_runtime_can_leave_owner_resolution_to_authenticated_surface(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ConversationStore(Path(directory) / "api.sqlite3")
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), store_factory=lambda config: store,
            )
            self.assertIsNone(runtime.owner_id)
            runtime.close()

    def test_rejects_invalid_owner_scope_before_opening_store(self):
        opened = []
        with self.assertRaisesRegex(ValueError, "owner_id"):
            build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), owner_id=" ",
                store_factory=lambda config: opened.append(True),
            )
        self.assertEqual(opened, [])

    def test_rejects_invalid_dependencies_before_opening_store(self):
        opened = []
        with self.assertRaisesRegex(TypeError, "AgentExecutionLoop"):
            build_conversation_application_runtime(
                {}, agent_loop=object(), store_factory=lambda config: opened.append(True),
            )
        self.assertEqual(opened, [])


    def test_startup_rollback_preserves_store_and_dependencies_for_retry(self):
        class Flaky:
            def __init__(self, name):
                self.name = name
                self.calls = 0

            def close(self):
                self.calls += 1
                if self.calls == 1:
                    raise OSError(self.name + " temporary close failure")

        store = Flaky("store")
        dependency = Flaky("dependency")
        startup_error = RuntimeError("conversation construction failed")
        with self.assertRaisesRegex(RuntimeError, "conversation construction failed") as caught:
            build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(),
                store_factory=lambda config: store,
                owned_resources=(dependency,),
            ) if False else self._build_with_failure(store, dependency, startup_error)
        self.assertIs(caught.exception, startup_error)
        lifecycle = getattr(startup_error, "yuki_cleanup_lifecycle", None)
        self.assertIsNotNone(lifecycle)
        self.assertEqual((store.calls, dependency.calls), (1, 1))
        lifecycle.close()
        self.assertEqual((store.calls, dependency.calls), (2, 2))

    @staticmethod
    def _build_with_failure(store, dependency, startup_error):
        from unittest.mock import patch
        with patch("core.conversation_application_runtime.ConversationService", side_effect=startup_error):
            return build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(),
                store_factory=lambda config: store,
                owned_resources=(dependency,),
            )

    def test_shared_lifecycle_closes_store_then_owned_resources_and_retries(self):
        from core.conversation_application_runtime import ConversationApplicationRuntime

        events = []

        class Resource:
            def __init__(self, name, fail_once=False):
                self.name = name
                self.fail_once = fail_once

            def close(self):
                events.append(self.name)
                if self.fail_once:
                    self.fail_once = False
                    raise OSError("temporary failure")

        store = Resource("store")
        dependency = Resource("dependency", fail_once=True)
        runtime = ConversationApplicationRuntime(
            conversations=object(), store=store, owned_resources=(dependency,),
        )
        with self.assertRaisesRegex(RuntimeError, "shutdown failed"):
            runtime.close()
        self.assertFalse(runtime.closed)
        runtime.close()
        self.assertTrue(runtime.closed)
        self.assertEqual(events, ["store", "dependency", "dependency"])


if __name__ == "__main__":
    unittest.main()
