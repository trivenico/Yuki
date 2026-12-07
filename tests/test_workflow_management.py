import tempfile
import unittest
from pathlib import Path

from automation.workflow_approval import AuthenticatedPrincipal
from automation.workflow_management import WorkflowManagementService
from automation.workflow_store import WorkflowConflict, WorkflowRunStore, WorkflowTransitionError


class WorkflowManagementServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "workflows.sqlite3"))
        permissions = frozenset({"workflow:read", "workflow:approve", "workflow:cancel", "workflow:retry"})
        self.contexts = {
            "alice": AuthenticatedPrincipal("alice", "alice-session", permissions),
            "bob": AuthenticatedPrincipal("bob", "bob-session", permissions),
            "reader": AuthenticatedPrincipal("alice", "alice-session", frozenset({"workflow:read"})),
        }
        self.service = WorkflowManagementService(self.store, principal_resolver=lambda context: self.contexts[context])

    def create(self, owner="alice", key="run"):
        return self.store.create(
            idempotency_key=key, workflow_name="private-job",
            definition=[{"name": "step", "action": "emit", "argument": "safe", "requires_approval": False}],
            owner_hash=self.store.owner_digest(owner),
        )

    def test_list_and_detail_are_owner_scoped(self):
        alice = self.create(key="alice")
        bob = self.create(owner="bob", key="bob")
        self.assertEqual([r.run_id for r in self.service.list(request_context="alice")], [alice.run_id])
        self.assertEqual(self.service.get(alice.run_id, request_context="alice").run_id, alice.run_id)
        with self.assertRaises(KeyError):
            self.service.get(bob.run_id, request_context="alice")

    def test_legacy_unowned_runs_are_hidden(self):
        legacy = self.store.create(idempotency_key="legacy", workflow_name="legacy",
            definition=[{"name": "step", "action": "emit", "argument": "safe", "requires_approval": False}])
        self.assertEqual(self.service.list(request_context="alice"), [])
        with self.assertRaises(KeyError):
            self.service.get(legacy.run_id, request_context="alice")

    def test_cross_owner_cancel_is_hidden(self):
        run = self.create(owner="alice", key="cross")
        with self.assertRaises(KeyError):
            self.service.cancel(run.run_id, request_context="bob", expected_version=run.version)
        self.assertEqual(self.store.get(run.run_id).state, "queued")

    def test_cancel_is_versioned_and_audited(self):
        run = self.create(key="cancel")
        cancelled = self.service.cancel(run.run_id, request_context="alice", expected_version=run.version)
        self.assertEqual(cancelled.state, "cancelled")
        events = self.store.list_task_events(run.run_id)
        self.assertEqual(events[-1].kind, "task.cancelled")
        self.assertEqual(events[-1].actor_id, "alice")

    def test_retry_only_requeues_failed_workflow_and_is_audited(self):
        run = self.create(key="retry")
        running = self.store.transition(run.run_id, expected_version=run.version, to_state="running", lease_owner="worker")
        failed = self.store.transition(running.run_id, expected_version=running.version, to_state="failed", error_code="temporary")
        retried = self.service.retry(run.run_id, request_context="alice", expected_version=failed.version)
        self.assertEqual(retried.state, "queued")
        event = self.store.list_task_events(run.run_id)[-1]
        self.assertEqual(event.kind, "task.progress")
        self.assertEqual(event.payload["action"], "retry")
        with self.assertRaises(WorkflowTransitionError):
            self.service.retry(run.run_id, request_context="alice", expected_version=retried.version)

    def test_cancel_requires_permission_and_stale_version_fails(self):
        run = self.create(key="stale")
        with self.assertRaises(PermissionError):
            self.service.cancel(run.run_id, request_context="reader", expected_version=run.version)
        with self.assertRaises(WorkflowConflict):
            self.service.cancel(run.run_id, request_context="alice", expected_version=run.version + 1)
        self.assertEqual(self.store.get(run.run_id).state, "queued")


if __name__ == "__main__":
    unittest.main()
