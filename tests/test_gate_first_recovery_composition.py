import tempfile
import unittest
from pathlib import Path

from automation.gate_first_recovery_composition import build_gate_first_recovery_scheduler
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class GateFirstRecoveryCompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workflow = WorkflowRunStore(str(Path(self.tmp.name) / "workflow.sqlite3"))
        self.runtime = TaskRuntime(self.workflow, authorize=lambda actor, action, task: actor == "recovery-service")
        self.evidence_path = str(Path(self.tmp.name) / "review-evidence.sqlite3")
        self.callbacks = {
            "resolve_owner": lambda principal: "tenant-a" if principal == "authenticated-a" else None,
            "staging_authorize": lambda actor, action, task: actor == "tenant-a",
            "staging_task_state": lambda actor, task: "unavailable",
            "evidence_authorize": lambda actor, action, resource: actor == "tenant-a",
            "evidence_task_state": lambda actor, task: "unavailable",
            "review_allows_evidence": lambda actor, review, reference, digest: False,
            "evidence_audit": lambda event: None,
            "recovery_observe_authorize": lambda actor, action, resource: (
                actor == "tenant-a" and action == "agent:recovery:observe"
            ),
            "recovery_cycle_interrupt_authorize": lambda actor, action, resource: (
                actor == "tenant-a" and action == "agent:recovery:cycle:interrupt"
            ),
            "recovery_cycle_resolve_authorize": lambda actor, action, resource: (
                actor == "tenant-a" and action == "agent:recovery:cycle:resolve"
            ),
        }

    def build(self, **overrides):
        args = dict(
            workflow_store=self.workflow,
            runtime=self.runtime,
            service_actor_id="recovery-service",
            evidence_database_path=self.evidence_path,
            **self.callbacks,
        )
        args.update(overrides)
        return build_gate_first_recovery_scheduler(**args)

    def test_composes_shared_workflow_stager_and_separate_review_vault(self):
        scheduler = self.build()
        supervisor = scheduler.supervisor
        recovery = supervisor.recovery
        stager = supervisor.evidence_stager
        evidence_store = recovery.evidence_persister.evidence_store

        self.assertIs(stager, recovery.evidence_stager)
        self.assertEqual(stager.database_path, self.workflow.database_path)
        self.assertNotEqual(evidence_store.database_path, self.workflow.database_path)
        self.assertEqual(recovery.runtime, self.runtime)
        self.assertEqual(recovery.actor_id, "recovery-service")
        report = scheduler.run_cycle(principal="authenticated-a")
        self.assertTrue(report.idle)
        self.assertIsNotNone(report.cycle_id)
        cycle_rows = supervisor.cycle_ledger.list_for_owner(actor_id="tenant-a")
        self.assertEqual(len(cycle_rows), 1)
        self.assertEqual(cycle_rows[0]["cycle_id"], report.cycle_id)
        self.assertEqual(cycle_rows[0]["attempted_count"], 0)

    def test_rejects_runtime_bound_to_another_workflow_store(self):
        other = WorkflowRunStore(str(Path(self.tmp.name) / "other.sqlite3"))
        runtime = TaskRuntime(other, authorize=lambda actor, action, task: True)
        with self.assertRaisesRegex(ValueError, "share one workflow store"):
            self.build(runtime=runtime)

    def test_rejects_evidence_vault_path_aliasing_workflow_journal(self):
        with self.assertRaisesRegex(ValueError, "distinct database paths"):
            self.build(evidence_database_path=self.workflow.database_path)

    def test_requires_all_trusted_adapters(self):
        with self.assertRaisesRegex(TypeError, "trusted callback"):
            self.build(staging_authorize=None)
        with self.assertRaisesRegex(TypeError, "trusted callback"):
            self.build(recovery_observe_authorize=None)
        with self.assertRaisesRegex(TypeError, "trusted callback"):
            self.build(recovery_cycle_interrupt_authorize=None)
        with self.assertRaisesRegex(TypeError, "trusted callback"):
            self.build(recovery_cycle_resolve_authorize=None)


if __name__ == "__main__":
    unittest.main()
