import tempfile
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.agent_task_handler import AgentTaskHandler
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.working_memory import WorkingMemory
from yuki_agent_runtime import TaskStore


class _DenyPolicy:
    def authorize_tool(self, name):
        return False


class AgentTaskWorkingMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite")
        self.memory = WorkingMemory()
        self.seen_system_text = []
        protocol = StructuredToolProtocol(GuardedToolRuntime({}, _DenyPolicy()))

        def model(**kwargs):
            self.seen_system_text.append(kwargs["messages"][0]["content"])
            return {"text": "done", "tool_calls": {"tool_calls": []}}

        self.loop = AgentExecutionLoop(model, protocol)
        self.handler = AgentTaskHandler(
            task_store=self.store,
            agent_loop=self.loop,
            tool_definitions=[],
            working_memory=self.memory,
        )

    def tearDown(self):
        self.memory.close()
        self.temp.cleanup()

    def test_injects_only_persisted_owner_session_task_scope_and_clears_on_success(self):
        task = self.store.submit(
            "agent", {"user_text": "continue", "owner_id": "spoofed"},
            approval_required=False, owner_id="owner-real", session_id="session-real",
        )
        task = self.store.claim_next("worker-1")
        owner_scope = task["memory_owner_scope"]
        conversation_scope = task["memory_conversation_scope"]
        self.memory.add(
            owner_id=owner_scope, conversation_id=conversation_scope,
            task_id=task["id"], content="Use the previously selected project constraints.",
        )
        self.memory.add(
            owner_id="another-owner", conversation_id=conversation_scope,
            task_id=task["id"], content="must never appear",
        )

        result = self.handler(
            task, cancel_check=lambda: False, on_event=lambda *_args: None,
        )

        self.assertEqual(result["status"], "completed")
        self.assertIn("previously selected project constraints", self.seen_system_text[0])
        self.assertNotIn("must never appear", self.seen_system_text[0])
        self.assertEqual(
            self.memory.read(
                owner_id=owner_scope, conversation_id=conversation_scope,
                task_id=task["id"],
            ),
            [],
        )

    def test_missing_persisted_identity_fails_closed_when_memory_is_enabled(self):
        self.store.submit(
            "agent", {"user_text": "continue"}, approval_required=False,
        )
        task = self.store.claim_next("worker-1")
        with self.assertRaisesRegex(ValueError, "persisted owner/session identity"):
            self.handler(
                task, cancel_check=lambda: False, on_event=lambda *_args: None,
            )


if __name__ == "__main__":
    unittest.main()
