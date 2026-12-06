import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.execution_evidence_stager import ExecutionEvidenceStager
from automation.gate_first_recovery_supervisor import GateFirstCodingRecoverySupervisor
from automation.workflow_store import WorkflowRunStore


class FakeRecovery:
    def __init__(self, stager, *, fail=()):
        self.evidence_stager = stager
        self.fail = set(fail)
        self.calls = []

    def recover(self, *, owner_id, task_id):
        self.calls.append((owner_id, task_id))
        if task_id in self.fail:
            raise RuntimeError("simulated promotion failure")
        return SimpleNamespace(state="succeeded")


class GateFirstRecoverySupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "workflow.sqlite3"))
        self.states = {
            ("alice", "task-1"): "running",
            ("alice", "task-2"): "running",
            ("bob", "other-task"): "running",
        }
        self.stager = ExecutionEvidenceStager(
            self.store,
            authorize=lambda actor, action, task: (
                (actor == "alice" and action in {"agent:evidence:stage", "agent:evidence:recover"}
                 and task in {"task-1", "task-2"})
                or (actor == "alice" and action == "agent:evidence:recover:list" and task == "")
            ),
            task_state=lambda actor, task: self.states.get((actor, task), "unavailable"),
        )
        for task_id in ("task-1", "task-2"):
            self.stager.stage(owner_id="alice", task_id=task_id, content=task_id.encode())
        self.states[("alice", "task-1")] = "succeeded"
        self.states[("alice", "task-2")] = "succeeded"

    def test_cycle_recovers_bounded_owner_scoped_batch_and_reports_failures(self):
        recovery = FakeRecovery(self.stager, fail={"task-2"})
        supervisor = GateFirstCodingRecoverySupervisor(
            evidence_stager=self.stager, recovery=recovery,
        )
        report = supervisor.run_cycle(owner_id="alice", max_tasks=2)
        self.assertEqual(set(report.attempted_task_ids), {"task-1", "task-2"})
        self.assertEqual(report.recovered_task_ids, ("task-1",))
        self.assertEqual(report.failed_task_ids, ("task-2",))
        self.assertEqual(report.attempted_count, 2)
        self.assertEqual(report.recovered_count, 1)
        self.assertEqual(report.failed_count, 1)
        self.assertEqual(len(recovery.calls), 2)

    def test_cycle_does_not_discover_other_owners_or_non_succeeded_tasks(self):
        recovery = FakeRecovery(self.stager)
        supervisor = GateFirstCodingRecoverySupervisor(
            evidence_stager=self.stager, recovery=recovery,
        )
        report = supervisor.run_cycle(owner_id="alice", max_tasks=10)
        self.assertEqual(set(report.attempted_task_ids), {"task-1", "task-2"})
        self.assertTrue(all(owner == "alice" for owner, _ in recovery.calls))

    def test_lost_cycle_fence_stops_before_next_recovery_task(self):
        class FencedLedger:
            def __init__(self):
                self.heartbeats = 0
                self.interrupted = []

            def start_cycle(self, *, owner_id):
                return "cycle-1"

            def heartbeat(self, *, owner_id, cycle_id):
                self.heartbeats += 1
                if self.heartbeats == 2:
                    raise RuntimeError("cycle fence lost")

            def finish_cycle(self, **kwargs):
                raise AssertionError("fenced cycle must not finish normally")

            def interrupt_cycle(self, *, owner_id, cycle_id):
                self.interrupted.append((owner_id, cycle_id))

        recovery = FakeRecovery(self.stager)
        ledger = FencedLedger()
        supervisor = GateFirstCodingRecoverySupervisor(
            evidence_stager=self.stager, recovery=recovery, cycle_ledger=ledger,
        )
        with self.assertRaisesRegex(RuntimeError, "cycle fence lost"):
            supervisor.run_cycle(owner_id="alice", max_tasks=2)
        self.assertEqual(len(recovery.calls), 1)
        self.assertEqual(ledger.interrupted, [("alice", "cycle-1")])

    def test_rejects_noncanonical_owner_identity_without_normalizing(self):
        supervisor = GateFirstCodingRecoverySupervisor(
            evidence_stager=self.stager, recovery=FakeRecovery(self.stager),
        )
        for owner in (" alice", "alice ", "alice" + chr(10), "alice" + chr(0), "alice" + chr(127), "", " "):
            with self.subTest(owner=owner):
                with self.assertRaises(ValueError):
                    supervisor.run_cycle(owner_id=owner)

    def test_requires_shared_stager_and_bounded_limits(self):
        recovery = FakeRecovery(self.stager)
        with self.assertRaises(ValueError):
            GateFirstCodingRecoverySupervisor(
                evidence_stager=self.stager,
                recovery=FakeRecovery(object()),
            )
        supervisor = GateFirstCodingRecoverySupervisor(
            evidence_stager=self.stager, recovery=recovery,
        )
        with self.assertRaises(ValueError):
            supervisor.run_cycle(owner_id="alice", max_tasks=0)


if __name__ == "__main__":
    unittest.main()
