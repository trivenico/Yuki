import tempfile
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_application_runtime import build_conversation_application_runtime
from core.resource_lifecycle import ResourceShutdownError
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

    def test_startup_error_remains_primary_when_store_cleanup_fails(self):
        from unittest.mock import patch

        class BrokenStore:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1
                raise OSError("store cleanup failed")

        store = BrokenStore()
        with patch(
            "core.conversation_application_runtime.ConversationService",
            side_effect=ValueError("conversation composition failed"),
        ):
            with self.assertRaisesRegex(
                ValueError, "conversation composition failed"
            ) as raised:
                build_conversation_application_runtime(
                    {}, agent_loop=_agent_loop(), owner_id="local-owner",
                    store_factory=lambda config: store,
                )

        self.assertEqual(store.close_calls, 1)
        self.assertIsInstance(raised.exception.__cause__, ResourceShutdownError)

    def test_base_exception_during_composition_still_closes_store(self):
        from unittest.mock import patch

        class BrokenStore:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1
                raise OSError("store cleanup failed")

        store = BrokenStore()
        with patch(
            "core.conversation_application_runtime.ConversationService",
            side_effect=KeyboardInterrupt("startup interrupted"),
        ):
            with self.assertRaisesRegex(KeyboardInterrupt, "startup interrupted") as raised:
                build_conversation_application_runtime(
                    {}, agent_loop=_agent_loop(), owner_id="local-owner",
                    store_factory=lambda config: store,
                )

        self.assertEqual(store.close_calls, 1)
        self.assertIsInstance(raised.exception.__cause__, ResourceShutdownError)

    def test_failed_store_shutdown_remains_retryable(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ConversationStore(Path(directory) / "retry.sqlite3")
            close_calls = 0

            def fail_once():
                nonlocal close_calls
                close_calls += 1
                if close_calls == 1:
                    raise OSError("temporary store shutdown failure")

            # Preserve the real store type contract while injecting a transient
            # shutdown fault at the resource lifecycle boundary.
            store.close = fail_once
            runtime = build_conversation_application_runtime(
                {}, agent_loop=_agent_loop(), owner_id="local-owner",
                store_factory=lambda config: store,
            )
            with self.assertRaises(ResourceShutdownError):
                runtime.close()
            self.assertFalse(runtime.closed)

            runtime.close()
            self.assertTrue(runtime.closed)
            runtime.close()
            self.assertEqual(close_calls, 2)


if __name__ == "__main__":
    unittest.main()
