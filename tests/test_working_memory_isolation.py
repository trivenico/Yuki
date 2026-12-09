import unittest

from core.working_memory import WorkingMemory


class WorkingMemoryIsolationTests(unittest.TestCase):
    def test_entries_are_isolated_by_owner_conversation_and_task(self):
        memory = WorkingMemory()
        memory.add(owner_id="owner-a", conversation_id="chat-a", task_id="task-a",
                   content="Task A confidential scratch data")
        memory.add(owner_id="owner-a", conversation_id="chat-a", task_id="task-b",
                   content="Task B separate scratch data")
        memory.add(owner_id="owner-b", conversation_id="chat-a", task_id="task-a",
                   content="Owner B private scratch data")
        memory.add(owner_id="owner-a", conversation_id="chat-b", task_id="task-a",
                   content="Other conversation scratch data")

        self.assertEqual(
            memory.read(owner_id="owner-a", conversation_id="chat-a", task_id="task-a"),
            [{"content": "Task A confidential scratch data"}],
        )
        self.assertEqual(
            memory.read(owner_id="owner-a", conversation_id="chat-a", task_id="task-b"),
            [{"content": "Task B separate scratch data"}],
        )
        self.assertEqual(
            memory.read(owner_id="owner-b", conversation_id="chat-a", task_id="task-a"),
            [{"content": "Owner B private scratch data"}],
        )
        self.assertEqual(
            memory.read(owner_id="owner-a", conversation_id="chat-b", task_id="task-a"),
            [{"content": "Other conversation scratch data"}],
        )

    def test_task_scoped_notes_are_not_visible_in_conversation_scope(self):
        memory = WorkingMemory()
        memory.add(owner_id="owner-a", conversation_id="chat-a", task_id="task-a",
                   content="Task-specific note")
        self.assertEqual(
            memory.read(owner_id="owner-a", conversation_id="chat-a"),
            [],
        )

    def test_expired_entries_are_removed_without_cross_scope_effects(self):
        now = [100.0]
        memory = WorkingMemory(ttl_seconds=30, clock=lambda: now[0])
        memory.add(owner_id="owner-a", conversation_id="chat-a", content="expires")
        memory.add(owner_id="owner-b", conversation_id="chat-a", content="still private")
        now[0] = 131.0
        self.assertEqual(memory.read(owner_id="owner-a", conversation_id="chat-a"), [])
        self.assertEqual(
            memory.read(owner_id="owner-b", conversation_id="chat-a"),
            [{"content": "still private"}],
        )

    def test_noncanonical_scope_identifiers_are_rejected_without_aliasing(self):
        memory = WorkingMemory()
        invalid_scopes = (
            {"owner_id": " owner-a", "conversation_id": "chat-a"},
            {"owner_id": "owner-a", "conversation_id": "chat-a "},
            {"owner_id": "owner-a\\n", "conversation_id": "chat-a"},
            {"owner_id": "owner-a", "conversation_id": "chat-a", "task_id": " task-a"},
            {"owner_id": "owner-a", "conversation_id": "chat-a", "task_id": "task-a\\x7f"},
        )
        for scope in invalid_scopes:
            with self.subTest(scope=scope):
                with self.assertRaises(ValueError):
                    memory.read(**scope)

    def test_scope_limit_evicts_oldest_scope_without_merging_data(self):
        memory = WorkingMemory(max_scopes=2)
        memory.add(owner_id="owner-a", conversation_id="chat-a", content="oldest")
        memory.add(owner_id="owner-a", conversation_id="chat-b", content="middle")
        memory.add(owner_id="owner-b", conversation_id="chat-a", content="newest")
        self.assertEqual(memory.read(owner_id="owner-a", conversation_id="chat-a"), [])
        self.assertEqual(
            memory.read(owner_id="owner-a", conversation_id="chat-b"),
            [{"content": "middle"}],
        )
        self.assertEqual(
            memory.read(owner_id="owner-b", conversation_id="chat-a"),
            [{"content": "newest"}],
        )


if __name__ == "__main__":
    unittest.main()
