import hashlib
import tempfile
import unittest
from pathlib import Path

from automation.execution_evidence_stager import (
    ExecutionEvidenceStager,
    StagedEvidenceConflict,
    StagedEvidenceDenied,
    StagedEvidenceError,
)
from automation.workflow_store import WorkflowRunStore


class ExecutionEvidenceStagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "workflow.sqlite3"))
        self.states = {("alice", "task-1"): "running", ("alice", "task-2"): "running"}
        self.allowed = True
        self.stager = ExecutionEvidenceStager(
            self.store,
            authorize=lambda actor, action, task: (
                self.allowed and actor == "alice"
                and ((task in {"task-1", "task-2"} and action in {"agent:evidence:stage", "agent:evidence:recover"})
                     or (task == "" and action == "agent:evidence:recover:list"))
            ),
            task_state=lambda actor, task: self.states.get((actor, task), "unavailable"),
        )

    def test_stages_immutable_output_and_reads_only_after_success(self):
        payload = b"stdout:\npatch\nstderr:\n"
        first = self.stager.stage(owner_id="alice", task_id="task-1", content=payload)
        retry = self.stager.stage(owner_id="alice", task_id="task-1", content=payload)
        self.assertEqual(first, retry)
        self.assertEqual(first.sha256, hashlib.sha256(payload).hexdigest())
        with self.assertRaises(StagedEvidenceDenied):
            self.stager.get_for_succeeded_task(actor_id="alice", task_id="task-1")
        self.states[("alice", "task-1")] = "succeeded"
        recovered = self.stager.get_for_succeeded_task(actor_id="alice", task_id="task-1")
        self.assertEqual(recovered.content, payload)
        self.assertEqual(recovered.sha256, first.sha256)

    def test_rejects_replacement_bytes_for_same_task(self):
        self.stager.stage(owner_id="alice", task_id="task-1", content=b"original")
        with self.assertRaises(StagedEvidenceConflict):
            self.stager.stage(owner_id="alice", task_id="task-1", content=b"replacement")

    def test_rejects_unauthorized_stage_and_recovery(self):
        self.allowed = False
        with self.assertRaises(StagedEvidenceDenied):
            self.stager.stage(owner_id="alice", task_id="task-1", content=b"output")
        with self.assertRaises(StagedEvidenceDenied):
            self.stager.get_for_succeeded_task(actor_id="alice", task_id="task-1")

    def test_lists_only_owner_succeeded_staged_tasks_with_bounded_limit(self):
        self.stager.stage(owner_id="alice", task_id="task-1", content=b"one")
        self.stager.stage(owner_id="alice", task_id="task-2", content=b"two")
        self.states[("alice", "task-1")] = "succeeded"
        self.assertEqual(
            self.stager.list_recoverable_tasks(actor_id="alice", limit=1),
            ("task-1",),
        )
        self.states[("alice", "task-2")] = "succeeded"
        self.assertEqual(
            set(self.stager.list_recoverable_tasks(actor_id="alice", limit=2)),
            {"task-1", "task-2"},
        )
        self.assertEqual(
            self.stager.list_recoverable_tasks(actor_id="alice", limit=2, scan_limit=1),
            ("task-1",),
        )

    def test_bounded_recovery_scan_rotates_past_non_succeeded_tasks(self):
        self.stager.stage(owner_id="alice", task_id="task-1", content=b"older")
        self.stager.stage(owner_id="alice", task_id="task-2", content=b"newer")
        # The oldest record remains running and must not starve a later
        # succeeded task when the scheduler is restricted to one scan row.
        self.states[("alice", "task-2")] = "succeeded"
        self.assertEqual(
            self.stager.list_recoverable_tasks(
                actor_id="alice", limit=1, scan_limit=1,
            ),
            (),
        )
        self.assertEqual(
            self.stager.list_recoverable_tasks(
                actor_id="alice", limit=1, scan_limit=1,
            ),
            ("task-2",),
        )
        # The cursor wraps without becoming stuck at the end of the table.
        self.states[("alice", "task-1")] = "succeeded"
        self.assertEqual(
            self.stager.list_recoverable_tasks(
                actor_id="alice", limit=1, scan_limit=1,
            ),
            ("task-1",),
        )

    def test_recovery_cursor_survives_stager_recreation(self):
        self.stager.stage(owner_id="alice", task_id="task-1", content=b"older")
        self.stager.stage(owner_id="alice", task_id="task-2", content=b"newer")
        self.states[("alice", "task-2")] = "succeeded"
        self.assertEqual(
            self.stager.list_recoverable_tasks(
                actor_id="alice", limit=1, scan_limit=1,
            ),
            (),
        )
        # Recreate the stager against the same durable workflow database.
        restarted = ExecutionEvidenceStager(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice"
                and ((task in {"task-1", "task-2"} and action == "agent:evidence:recover")
                     or (task == "" and action == "agent:evidence:recover:list"))
            ),
            task_state=lambda actor, task: self.states.get((actor, task), "unavailable"),
        )
        self.assertEqual(
            restarted.list_recoverable_tasks(
                actor_id="alice", limit=1, scan_limit=1,
            ),
            ("task-2",),
        )

    def test_recoverable_task_listing_requires_dedicated_permission(self):
        self.allowed = False
        with self.assertRaises(StagedEvidenceDenied):
            self.stager.list_recoverable_tasks(actor_id="alice")

    def test_rejects_invalid_recovery_listing_bounds(self):
        with self.assertRaises(ValueError):
            self.stager.list_recoverable_tasks(actor_id="alice", limit=0)
        with self.assertRaises(ValueError):
            self.stager.list_recoverable_tasks(actor_id="alice", limit=2, scan_limit=0)

    def test_detects_staged_byte_corruption(self):
        self.stager.stage(owner_id="alice", task_id="task-1", content=b"output")
        self.states[("alice", "task-1")] = "succeeded"
        with self.store._connect() as db:
            db.execute(
                "UPDATE execution_evidence_staging SET content=? WHERE owner_id=? AND task_id=?",
                (b"tampered", "alice", "task-1"),
            )
        with self.assertRaises(StagedEvidenceError):
            self.stager.get_for_succeeded_task(actor_id="alice", task_id="task-1")


if __name__ == "__main__":
    unittest.main()
