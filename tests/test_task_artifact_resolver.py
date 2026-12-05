from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from automation.task_artifact_resolver import TaskArtifactEvidenceResolver


class TaskArtifactEvidenceResolverTests(unittest.TestCase):
    def setUp(self):
        from automation.task_runtime import TaskRuntime
        self.runtime = object.__new__(TaskRuntime)
        self.runtime.events = Mock()
        self.runtime.events.return_value = [
            SimpleNamespace(
                task_id="task-1", sequence=1, kind="task.progress",
                payload={"message": "not evidence"},
            ),
            SimpleNamespace(
                task_id="task-1", sequence=2, kind="task.artifact",
                payload={"artifact_type": "report", "reference": "artifact-1"},
            ),
        ]
        self.loader = Mock(return_value=b"approved artifact bytes")
        self.resolver = TaskArtifactEvidenceResolver(
            self.runtime, actor_id="alice", task_id="task-1",
            load_bytes=self.loader,
        )

    def test_only_journaled_reference_is_loaded_with_owner_and_task_scope(self):
        self.assertEqual(self.resolver("artifact-1"), b"approved artifact bytes")
        self.loader.assert_called_once_with("alice", "task-1", "artifact-1")
        self.runtime.events.assert_called_once_with(
            actor_id="alice", task_id="task-1", after_sequence=0, limit=100,
        )

    def test_unjournaled_reference_never_reaches_byte_loader(self):
        with self.assertRaises(KeyError):
            self.resolver("artifact-2")
        self.loader.assert_not_called()

    def test_mismatched_event_task_fails_closed(self):
        self.runtime.events.return_value[1] = SimpleNamespace(
            task_id="other-task", sequence=2, kind="task.artifact",
            payload={"artifact_type": "report", "reference": "artifact-1"},
        )
        with self.assertRaises(PermissionError):
            self.resolver("artifact-1")
        self.loader.assert_not_called()

    def test_oversized_or_nonbyte_content_rejected(self):
        self.loader.return_value = "not bytes"
        with self.assertRaises(ValueError):
            self.resolver("artifact-1")
        self.loader.return_value = b"x" * (2 * 1024 * 1024 + 1)
        with self.assertRaises(ValueError):
            self.resolver("artifact-1")

    def test_malformed_reference_rejected_before_event_scan(self):
        with self.assertRaises(ValueError):
            self.resolver("../secret")
        self.runtime.events.assert_not_called()


if __name__ == "__main__":
    unittest.main()
