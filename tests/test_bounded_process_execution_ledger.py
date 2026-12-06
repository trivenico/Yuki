import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from automation.process_identity import ProcessIdentity
from automation.bounded_process_execution_ledger import (
    BoundedProcessExecutionLedger,
    ProcessExecutionConflict,
    ProcessExecutionDenied,
    ProcessExecutionLedgerError,
)


class BoundedProcessExecutionLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.allowed = {"tenant-a", "tenant-b"}
        self.ledger = BoundedProcessExecutionLedger(
            str(Path(self.tmp.name) / "workflow.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor in self.allowed and action in {
                    "agent:process:execute", "agent:process:observe",
                    "agent:process:reconcile",
                }
            ),
            confirm_process_stopped=lambda owner, execution_id: True,
        )

    def test_registers_immutable_process_identity_before_start(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-identity",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        identity = ProcessIdentity(
            host_id="worker-host-a", boot_id="boot-123", pid=4321,
            start_ticks=98765, process_group_id=4321, session_id=4321,
        )
        self.ledger.register_process_identity(
            owner_id="tenant-a", execution_id="exec-identity", identity=identity
        )
        self.ledger.register_process_identity(
            owner_id="tenant-a", execution_id="exec-identity", identity=identity
        )
        with self.assertRaises(ProcessExecutionConflict):
            self.ledger.register_process_identity(
                owner_id="tenant-a", execution_id="exec-identity",
                identity=ProcessIdentity(
                    host_id="worker-host-a", boot_id="boot-123", pid=4322,
                    start_ticks=98765, process_group_id=4322, session_id=4322,
                ),
            )

    def test_process_identity_rejects_non_dedicated_group(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-bad-identity",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        with self.assertRaises(ValueError):
            self.ledger.register_process_identity(
                owner_id="tenant-a", execution_id="exec-bad-identity",
                identity=ProcessIdentity(
                    host_id="worker-host-a", boot_id="boot-123", pid=4321,
                    start_ticks=98765, process_group_id=1, session_id=4321,
                ),
            )

    def test_reserve_start_finish_and_owner_scoped_read(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-1",
            handler_id="recovery-v1", input_bytes=b'{"task":"task-1"}',
        )
        self.ledger.mark_running(owner_id="tenant-a", execution_id="exec-1")
        self.ledger.heartbeat(owner_id="tenant-a", execution_id="exec-1")
        self.ledger.finish(
            owner_id="tenant-a", execution_id="exec-1",
            status="succeeded", result_bytes=b'{"recovered":true}',
        )
        rows = self.ledger.list_for_owner(actor_id="tenant-a")
        self.assertEqual(rows[0]["status"], "succeeded")
        self.assertIsNotNone(rows[0]["result_sha256"])
        self.assertNotIn("task_id", rows[0])
        self.assertEqual(self.ledger.list_for_owner(actor_id="tenant-b"), ())

    def test_reservation_is_idempotent_only_for_exact_immutable_input(self):
        args = dict(
            owner_id="tenant-a", execution_id="exec-2",
            handler_id="recovery-v1", input_bytes=b"same",
        )
        self.assertEqual(self.ledger.reserve(**args), "exec-2")
        self.assertEqual(self.ledger.reserve(**args), "exec-2")
        with self.assertRaises(ProcessExecutionConflict):
            self.ledger.reserve(**{**args, "input_bytes": b"different"})

    def test_reservation_retry_cannot_replay_started_or_terminal_execution(self):
        args = dict(
            owner_id="tenant-a", execution_id="exec-no-replay",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        self.ledger.reserve(**args)
        self.ledger.mark_running(
            owner_id="tenant-a", execution_id="exec-no-replay"
        )
        with self.assertRaises(ProcessExecutionConflict):
            self.ledger.reserve(**args)

    def test_cross_owner_identifier_collision_does_not_disclose_record(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="shared-id",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        with self.assertRaises(ProcessExecutionConflict):
            self.ledger.reserve(
                owner_id="tenant-b", execution_id="shared-id",
                handler_id="recovery-v1", input_bytes=b"payload",
            )

    def test_reconcile_marks_abandoned_running_attempt_interrupted(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-3",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        self.ledger.mark_running(owner_id="tenant-a", execution_id="exec-3")
        cutoff = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        self.assertEqual(
            self.ledger.reconcile_abandoned(actor_id="tenant-a", older_than=cutoff), 1
        )
        row = self.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(row["failure_category"], "parent_interrupted")
        self.assertIsNone(row["result_sha256"])
        with self.assertRaises(ProcessExecutionLedgerError):
            self.ledger.heartbeat(owner_id="tenant-a", execution_id="exec-3")

    def test_exact_terminal_replay_is_idempotent_but_conflict_is_rejected(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-replay",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        self.ledger.mark_running(owner_id="tenant-a", execution_id="exec-replay")
        outcome = dict(
            owner_id="tenant-a", execution_id="exec-replay",
            status="succeeded", result_bytes=b'{"ok":true}',
        )
        self.ledger.finish(**outcome)
        self.ledger.finish(**outcome)
        with self.assertRaises(ProcessExecutionLedgerError):
            self.ledger.finish(**{**outcome, "result_bytes": b'{"ok":false}'})

    def test_reconcile_refuses_to_mark_process_interrupted_without_host_proof(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-still-alive",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        self.ledger.mark_running(owner_id="tenant-a", execution_id="exec-still-alive")
        ledger_without_host_proof = BoundedProcessExecutionLedger(
            str(Path(self.tmp.name) / "workflow.sqlite3"),
            authorize=lambda actor, action, resource: True,
            confirm_process_stopped=lambda owner, execution_id: False,
        )
        cutoff = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        self.assertEqual(
            ledger_without_host_proof.reconcile_abandoned(
                actor_id="tenant-a", older_than=cutoff
            ),
            0,
        )
        row = self.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "running")

    def test_concurrent_heartbeat_wins_over_stale_reconciliation_candidate(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-heartbeat-race",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        self.ledger.mark_running(owner_id="tenant-a", execution_id="exec-heartbeat-race")
        def verify_after_heartbeat(owner, execution_id):
            self.ledger.heartbeat(owner_id=owner, execution_id=execution_id)
            return True
        verifier = BoundedProcessExecutionLedger(
            str(Path(self.tmp.name) / "workflow.sqlite3"),
            authorize=lambda actor, action, resource: True,
            confirm_process_stopped=verify_after_heartbeat,
        )
        time.sleep(0.02)
        cutoff = datetime.now(timezone.utc).isoformat()
        self.assertEqual(
            verifier.reconcile_abandoned(actor_id="tenant-a", older_than=cutoff), 0
        )
        self.assertEqual(
            self.ledger.list_for_owner(actor_id="tenant-a")[0]["status"], "running"
        )

    def test_reconcile_fails_closed_when_host_supervisor_cannot_verify(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-unknown",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        self.ledger.mark_running(owner_id="tenant-a", execution_id="exec-unknown")
        def unavailable(owner, execution_id):
            raise RuntimeError("host supervisor unavailable")
        ledger_with_broken_host = BoundedProcessExecutionLedger(
            str(Path(self.tmp.name) / "workflow.sqlite3"),
            authorize=lambda actor, action, resource: True,
            confirm_process_stopped=unavailable,
        )
        cutoff = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        self.assertEqual(
            ledger_with_broken_host.reconcile_abandoned(
                actor_id="tenant-a", older_than=cutoff
            ),
            0,
        )
        self.assertEqual(
            self.ledger.list_for_owner(actor_id="tenant-a")[0]["status"], "running"
        )

    def test_reconcile_includes_old_reserved_attempt_and_requires_timezone(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-reserved",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        with self.assertRaises(ValueError):
            self.ledger.reconcile_abandoned(
                actor_id="tenant-a", older_than="2000-01-01T00:00:00"
            )
        cutoff = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        self.assertEqual(
            self.ledger.reconcile_abandoned(actor_id="tenant-a", older_than=cutoff), 1
        )
        self.assertEqual(
            self.ledger.list_for_owner(actor_id="tenant-a")[0]["status"], "interrupted"
        )


    def test_reconciliation_candidate_batch_is_bounded(self):
        for index in range(3):
            execution_id = f"exec-batch-{index}"
            self.ledger.reserve(
                owner_id="tenant-a", execution_id=execution_id,
                handler_id="recovery-v1", input_bytes=b"payload",
            )
            self.ledger.mark_running(owner_id="tenant-a", execution_id=execution_id)
        cutoff = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        self.assertEqual(
            self.ledger.reconcile_abandoned(
                actor_id="tenant-a", older_than=cutoff, limit=2
            ),
            2,
        )
        remaining = [
            row for row in self.ledger.list_for_owner(actor_id="tenant-a")
            if row["status"] == "running"
        ]
        self.assertEqual(len(remaining), 1)


    def test_reconciliation_cursor_rotates_past_unverifiable_candidates(self):
        execution_ids = ("exec-rotate-a", "exec-rotate-b", "exec-rotate-c")
        for execution_id in execution_ids:
            self.ledger.reserve(
                owner_id="tenant-a", execution_id=execution_id,
                handler_id="recovery-v1", input_bytes=b"payload",
            )
            self.ledger.mark_running(owner_id="tenant-a", execution_id=execution_id)
        cutoff = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        inspected = []
        self.ledger._confirm_process_stopped = (
            lambda owner, execution_id: inspected.append(execution_id) and False
        )
        self.assertEqual(
            self.ledger.reconcile_abandoned(
                actor_id="tenant-a", older_than=cutoff, limit=2
            ), 0
        )
        self.assertEqual(len(inspected), 2)
        inspected.clear()
        self.assertEqual(
            self.ledger.reconcile_abandoned(
                actor_id="tenant-a", older_than=cutoff, limit=2
            ), 0
        )
        self.assertEqual(len(inspected), 2)
        self.assertNotEqual(set(inspected), set(execution_ids[:2]))
        self.assertIn(execution_ids[2], inspected)

    def test_reconciliation_limit_must_be_bounded_integer(self):
        with self.assertRaises(ValueError):
            self.ledger.reconcile_abandoned(
                actor_id="tenant-a",
                older_than=datetime.now(timezone.utc).isoformat(),
                limit=0,
            )
        with self.assertRaises(ValueError):
            self.ledger.reconcile_abandoned(
                actor_id="tenant-a",
                older_than=datetime.now(timezone.utc).isoformat(),
                limit=True,
            )

    def test_terminal_outcome_requires_result_or_failure_category(self):
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-4",
            handler_id="recovery-v1", input_bytes=b"payload",
        )
        self.ledger.mark_running(owner_id="tenant-a", execution_id="exec-4")
        with self.assertRaises(ValueError):
            self.ledger.finish(
                owner_id="tenant-a", execution_id="exec-4",
                status="succeeded", result_bytes=None,
            )
        with self.assertRaises(ValueError):
            self.ledger.finish(
                owner_id="tenant-a", execution_id="exec-4",
                status="failed", failure_category="none",
            )

    def test_authorization_failure_and_invalid_identity_fail_closed(self):
        denied = BoundedProcessExecutionLedger(
            str(Path(self.tmp.name) / "denied.sqlite3"),
            authorize=lambda actor, action, resource: False,
            confirm_process_stopped=lambda owner, execution_id: True,
        )
        with self.assertRaises(ProcessExecutionDenied):
            denied.reserve(
                owner_id="tenant-a", execution_id="exec-5",
                handler_id="recovery-v1", input_bytes=b"payload",
            )
        with self.assertRaises(ValueError):
            self.ledger.reserve(
                owner_id=" tenant-a", execution_id="exec-6",
                handler_id="recovery-v1", input_bytes=b"payload",
            )


if __name__ == "__main__":
    unittest.main()
