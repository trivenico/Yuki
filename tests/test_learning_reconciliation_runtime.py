"""Composition tests for the authenticated learning maintenance runtime."""
from __future__ import annotations

from pathlib import Path
import tempfile
from time import monotonic, sleep
import unittest

from automation.hosted_specialist_runtime import (
    build_learning_reconciliation_supervisor,
)
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService


class _LearningService:
    def consent_state_for_owner(self, owner_id):
        return {
            "local_learning": True,
            "model_training": False,
            "consent_epoch": 0,
        }

    def record_task_outcome(self, owner_id, outcome, *, source_event_id,
                            expected_consent_epoch):
        return True


class LearningReconciliationRuntimeTests(unittest.TestCase):
    def _wait_for(self, predicate, timeout=3.0):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if predicate():
                return
            sleep(0.01)
        self.fail("learning_reconciliation_did_not_complete")

    def test_runtime_reconciles_only_enabled_authenticated_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            auth = BuiltInAuthService(str(root / "auth.sqlite3"))
            active = auth.create_account(
                "active.owner", "A secure password for active owner 1!",
            )
            disabled = auth.create_account(
                "disabled.owner", "A secure password for disabled owner 2!",
            )
            self.assertTrue(auth.disable_user(disabled.user_id))
            task_store = WorkflowRunStore(str(root / "tasks.sqlite3"))

            supervisor = build_learning_reconciliation_supervisor(
                task_store,
                auth_service=auth,
                learning_service=_LearningService(),
                lease_database_path=str(root / "leases.sqlite3"),
                interval_seconds=60,
                lease_ttl_seconds=30,
            )
            self.assertEqual(supervisor.health()["state"], "stopped")
            supervisor.start()
            self._wait_for(lambda: supervisor.health()["last_success_at"] is not None)
            supervisor.stop(timeout_seconds=2)

            health = supervisor.health()
            self.assertEqual(health["state"], "closed")
            self.assertEqual(health["last_error_code"], None)
            self.assertEqual(health["totals"]["owners"], 1)
            self.assertTrue(auth.is_active_user(active.user_id))
            self.assertFalse(auth.is_active_user(disabled.user_id))

    def test_runtime_requires_trusted_auth_and_learning_interfaces(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = WorkflowRunStore(str(root / "tasks.sqlite3"))
            with self.assertRaisesRegex(TypeError, "list_active_users"):
                build_learning_reconciliation_supervisor(
                    store,
                    auth_service=object(),
                    learning_service=_LearningService(),
                    lease_database_path=str(root / "leases.sqlite3"),
                )
            auth = BuiltInAuthService(str(root / "auth.sqlite3"))
            with self.assertRaisesRegex(TypeError, "consent_state"):
                build_learning_reconciliation_supervisor(
                    store,
                    auth_service=auth,
                    learning_service=object(),
                    lease_database_path=str(root / "leases.sqlite3"),
                )


if __name__ == "__main__":
    unittest.main()
