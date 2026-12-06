import tempfile
import unittest
from pathlib import Path

from automation.bounded_process_execution_ledger import BoundedProcessExecutionLedger
from automation.bounded_process_runner import BoundedProcessRunner

from automation.bounded_process_execution_service import BoundedProcessExecutionService


HANDLER = "tests.test_bounded_process_runner:echo_handler"


class BoundedProcessExecutionServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.allowed = {"tenant-a"}
        self.ledger = BoundedProcessExecutionLedger(
            str(Path(self.tmp.name) / "executions.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor in self.allowed and action in {
                    "agent:process:execute", "agent:process:observe",
                    "agent:process:reconcile",
                }
            ),
            confirm_process_stopped=lambda owner, execution_id: True,
        )
        self.runner = BoundedProcessRunner(
            timeout_seconds=5,
            allowed_handlers={HANDLER},
            termination_grace_seconds=0.1,
        )
        self.service = BoundedProcessExecutionService(
            runner=self.runner,
            ledger=self.ledger,
            host_id="test-worker-a",
            handler_registry={"echo-v1": HANDLER},
        )

    def test_execute_registers_identity_before_success_and_persists_result(self):
        result = self.service.execute(
            owner_id="tenant-a", execution_id="execution-1",
            handler_id="echo-v1", payload={"hello": "world"},
        )
        self.assertEqual(result.value["echo"], {"hello": "world"})
        row = self.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "succeeded")
        self.assertIsNotNone(row["result_sha256"])
        with self.ledger._connect() as db:
            identity = db.execute(
                """SELECT host_id, boot_id, pid, start_ticks,
                process_group_id, session_id FROM bounded_process_executions
                WHERE execution_id='execution-1'"""
            ).fetchone()
        self.assertEqual(identity[0], "test-worker-a")
        self.assertTrue(identity[1])
        self.assertGreater(identity[2], 1)
        self.assertEqual(identity[2], identity[4])
        self.assertEqual(identity[2], identity[5])

    def test_terminal_execution_id_cannot_be_replayed(self):
        self.service.execute(
            owner_id="tenant-a", execution_id="execution-replay",
            handler_id="echo-v1", payload={"one": 1},
        )
        with self.assertRaisesRegex(Exception, "already advanced"):
            self.service.execute(
                owner_id="tenant-a", execution_id="execution-replay",
                handler_id="echo-v1", payload={"one": 1},
            )
        row = self.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "succeeded")

    def test_rejects_unregistered_handler_id_without_creating_execution(self):
        with self.assertRaisesRegex(ValueError, "trusted operator registry"):
            self.service.execute(
                owner_id="tenant-a", execution_id="execution-2",
                handler_id=HANDLER, payload={},
            )
        self.assertEqual(self.ledger.list_for_owner(actor_id="tenant-a"), ())


    def test_oversized_payload_is_rejected_before_reservation(self):
        with self.assertRaisesRegex(ValueError, "configured size limit"):
            self.service.execute(
                owner_id="tenant-a", execution_id="oversized",
                handler_id="echo-v1", payload={"blob": "x" * (300 * 1024)},
            )
        self.assertEqual(self.ledger.list_for_owner(actor_id="tenant-a"), ())

    def test_timeout_before_identity_registration_keeps_reservation_nonterminal(self):
        from automation.bounded_process_runner import BoundedProcessTimedOut

        def timeout_before_start(**kwargs):
            raise BoundedProcessTimedOut("timeout before child registration")

        self.runner.run = timeout_before_start
        with self.assertRaises(BoundedProcessTimedOut):
            self.service.execute(
                owner_id="tenant-a", execution_id="startup-timeout",
                handler_id="echo-v1", payload={"x": 1},
            )
        row = self.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "reserved")
        with self.ledger._connect() as db:
            identity = db.execute(
                "SELECT pid FROM bounded_process_executions WHERE execution_id='startup-timeout'"
            ).fetchone()
        self.assertIsNone(identity[0])

    def test_cancel_before_identity_registration_keeps_reservation_nonterminal(self):
        from automation.bounded_process_runner import BoundedProcessCancelled

        def cancel_before_start(**kwargs):
            raise BoundedProcessCancelled("cancelled before child registration")

        self.runner.run = cancel_before_start
        with self.assertRaises(BoundedProcessCancelled):
            self.service.execute(
                owner_id="tenant-a", execution_id="startup-cancel",
                handler_id="echo-v1", payload={"x": 1},
            )
        row = self.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "reserved")
        with self.ledger._connect() as db:
            identity = db.execute(
                "SELECT pid FROM bounded_process_executions WHERE execution_id='startup-cancel'"
            ).fetchone()
        self.assertIsNone(identity[0])

    def test_execute_requires_canonical_payload(self):
        with self.assertRaises(TypeError):
            self.service.execute(
                owner_id="tenant-a", execution_id="execution-3",
                handler_id="echo-v1", payload=[],
            )


if __name__ == "__main__":
    unittest.main()
