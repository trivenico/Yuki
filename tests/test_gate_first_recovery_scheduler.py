import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.execution_evidence_stager import ExecutionEvidenceStager
from automation.gate_first_recovery_scheduler import (
    GateFirstAuthenticatedRecoveryScheduler,
    GateFirstRecoveryAuthorizationError,
)
from automation.gate_first_recovery_supervisor import GateFirstCodingRecoverySupervisor
from automation.workflow_store import WorkflowRunStore


class RecoverySchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "workflow.sqlite3"))
        self.states = {("tenant-a", "task-a"): "running", ("tenant-b", "task-b"): "running"}
        self.allowed_owner = "tenant-a"
        self.stager = ExecutionEvidenceStager(
            self.store,
            authorize=lambda actor, action, task: (
                actor == self.allowed_owner
                and ((action == "agent:evidence:stage" and task == "task-a")
                     or (action == "agent:evidence:recover" and task == "task-a")
                     or (action == "agent:evidence:recover:list" and task == ""))
            ),
            task_state=lambda actor, task: self.states.get((actor, task), "unavailable"),
        )
        self.stager.stage(owner_id="tenant-a", task_id="task-a", content=b"output")
        self.states[("tenant-a", "task-a")] = "succeeded"

        class Recovery:
            def __init__(inner, stager):
                inner.evidence_stager = stager
                inner.calls = []

            def recover(inner, *, owner_id, task_id):
                inner.calls.append((owner_id, task_id))
                return SimpleNamespace(state="succeeded")

        self.recovery = Recovery(self.stager)
        self.supervisor = GateFirstCodingRecoverySupervisor(
            evidence_stager=self.stager, recovery=self.recovery,
        )

    def test_authenticated_principal_resolves_canonical_owner(self):
        principal = object()
        scheduler = GateFirstAuthenticatedRecoveryScheduler(
            supervisor=self.supervisor,
            resolve_owner=lambda candidate: "tenant-a" if candidate is principal else None,
        )
        report = scheduler.run_cycle(principal=principal)
        self.assertEqual(report.recovered_task_ids, ("task-a",))
        self.assertEqual(self.recovery.calls, [("tenant-a", "task-a")])

    def test_graceful_shutdown_stops_before_next_recovery_task(self):
        principal = object()
        scheduler = GateFirstAuthenticatedRecoveryScheduler(
            supervisor=self.supervisor,
            resolve_owner=lambda candidate: "tenant-a" if candidate is principal else None,
        )
        report = scheduler.run_cycle(principal=principal, should_stop=lambda: True)
        self.assertTrue(report.interrupted)
        self.assertEqual(report.status, "interrupted")
        self.assertEqual(report.attempted_task_ids, ())
        self.assertEqual(self.recovery.calls, [])

    def test_shutdown_probe_must_return_boolean(self):
        scheduler = GateFirstAuthenticatedRecoveryScheduler(
            supervisor=self.supervisor, resolve_owner=lambda principal: "tenant-a",
        )
        with self.assertRaises(TypeError):
            scheduler.run_cycle(principal=object(), should_stop=lambda: 1)

    def test_untrusted_or_unmapped_principal_fails_closed(self):
        scheduler = GateFirstAuthenticatedRecoveryScheduler(
            supervisor=self.supervisor,
            resolve_owner=lambda principal: None,
        )
        with self.assertRaises(GateFirstRecoveryAuthorizationError):
            scheduler.run_cycle(principal={"owner_id": "tenant-a"})
        with self.assertRaises(GateFirstRecoveryAuthorizationError):
            scheduler.run_cycle(principal=None)
        self.assertEqual(self.recovery.calls, [])

    def test_resolver_failure_is_denied_without_leaking_exception(self):
        def broken_resolver(principal):
            raise RuntimeError("internal directory details")

        scheduler = GateFirstAuthenticatedRecoveryScheduler(
            supervisor=self.supervisor, resolve_owner=broken_resolver,
        )
        with self.assertRaises(GateFirstRecoveryAuthorizationError) as caught:
            scheduler.run_cycle(principal=object())
        self.assertNotIn("internal directory details", str(caught.exception))
        self.assertEqual(self.recovery.calls, [])

    def test_invalid_owner_resolution_fails_closed(self):
        for invalid in (
            "", "  ", " tenant-a", "tenant-a ", "tenant\na",
            "x" * 201, "tenant\x00a", "tenant\x7fa", 123,
        ):
            scheduler = GateFirstAuthenticatedRecoveryScheduler(
                supervisor=self.supervisor, resolve_owner=lambda principal, value=invalid: value,
            )
            with self.subTest(invalid=invalid):
                with self.assertRaises(GateFirstRecoveryAuthorizationError):
                    scheduler.run_cycle(principal=object())


if __name__ == "__main__":
    unittest.main()
