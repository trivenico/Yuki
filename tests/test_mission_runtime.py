import tempfile
import unittest
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent
from automation.mission_runtime import build_single_owner_mission_runtime
from automation.worker_health_store import WorkerHealthEventStore
from core.auth import SingleOwnerAuthService


class FakeProvider:
    def is_available(self):
        return True

    def generate(self, prompt):
        return "bounded test output"


class FakeProviderManager:
    def create_selected_adapter(self):
        return FakeProvider()


class MissionRuntimeCompositionTests(unittest.TestCase):
    def test_provider_worker_gets_finite_supervisor_but_remains_disabled_without_permit(self):
        with tempfile.TemporaryDirectory() as root:
            auth = SingleOwnerAuthService(
                str(Path(root) / "auth.sqlite3"), password_iterations=100_000,
            )
            auth.bootstrap_owner("owner", "a-long-test-password")
            runtime = build_single_owner_mission_runtime(
                auth_service=auth,
                database_path=str(Path(root) / "missions.sqlite3"),
                agents=(
                    SpecialistAgent(
                        "reviewer", "Code review specialist",
                        frozenset({"code-reviewer"}), "emit",
                    ),
                ),
                provider_manager=FakeProviderManager(),
                agent_roles={"reviewer": "coding"},
                # No execution permit: composition is not authorization to execute.
            )

            self.assertIsNotNone(runtime.worker)
            self.assertIsNotNone(runtime.delegation_loop)
            self.assertIsNotNone(runtime.worker_supervisor)
            runtime.worker.on_lease_heartbeat_lost(runtime.worker.worker_id)
            heartbeat_events = runtime.worker_event_store.list_for_owner(
                owner_id=runtime.authorizer.owner_id,
            )
            self.assertEqual(heartbeat_events[-1].kind, "lease_heartbeat_lost")
            self.assertEqual(heartbeat_events[-1].worker_id, runtime.worker.worker_id)
            self.assertEqual(heartbeat_events[-1].metadata, {"error_code": "lease_lost"})
            self.assertEqual(
                runtime.worker_supervisor.recovery_actor_id,
                runtime.authorizer.SUPERVISOR_PRINCIPAL_ID,
            )
            self.assertIsNone(runtime.worker.run_once())
            self.assertFalse(runtime.authorizer.authorize_task_runtime(
                runtime.authorizer.WORKER_PRINCIPAL_ID, "task:recover", "",
            ))
            self.assertTrue(runtime.authorizer.authorize_task_runtime(
                runtime.authorizer.SUPERVISOR_PRINCIPAL_ID, "task:recover", "",
            ))
            report = runtime.worker_supervisor.run_cycle()
            self.assertTrue(report.idle)
            self.assertEqual(report.status, "disabled")
            events = runtime.worker_event_store.list_for_owner(
                owner_id=runtime.authorizer.owner_id,
            )
            self.assertEqual([event.kind for event in events], ["worker_configured"])
            self.assertTrue(runtime.shutdown())
            events = runtime.worker_event_store.list_for_owner(
                owner_id=runtime.authorizer.owner_id,
            )
            self.assertEqual(
                [event.kind for event in events],
                ["worker_configured", "worker_stopping", "worker_stopped"],
            )
            with self.assertRaises(PermissionError):
                runtime.task_runtime.recover_expired(
                    actor_id=runtime.authorizer.WORKER_PRINCIPAL_ID,
                )

    def test_journal_failure_does_not_prevent_worker_shutdown(self):
        class BrokenEventStore(WorkerHealthEventStore):
            def append(self, **kwargs):
                raise OSError("private storage diagnostic")

        with tempfile.TemporaryDirectory() as root:
            auth = SingleOwnerAuthService(
                str(Path(root) / "auth.sqlite3"), password_iterations=100_000,
            )
            auth.bootstrap_owner("owner", "a-long-test-password")
            runtime = build_single_owner_mission_runtime(
                auth_service=auth,
                database_path=str(Path(root) / "missions.sqlite3"),
                agents=(
                    SpecialistAgent(
                        "reviewer", "Code review specialist",
                        frozenset({"code-reviewer"}), "emit",
                    ),
                ),
                provider_manager=FakeProviderManager(),
                agent_roles={"reviewer": "coding"},
            )
            object.__setattr__(runtime, "worker_event_store", BrokenEventStore(
                str(Path(root) / "broken-events.sqlite3"),
            ))
            self.assertTrue(runtime.shutdown())
            self.assertTrue(runtime.worker.shutdown_requested)

    def test_without_provider_worker_supervisor_is_absent(self):
        with tempfile.TemporaryDirectory() as root:
            auth = SingleOwnerAuthService(
                str(Path(root) / "auth.sqlite3"), password_iterations=100_000,
            )
            auth.bootstrap_owner("owner", "a-long-test-password")
            runtime = build_single_owner_mission_runtime(
                auth_service=auth,
                database_path=str(Path(root) / "missions.sqlite3"),
                agents=(
                    SpecialistAgent(
                        "reviewer", "Code review specialist",
                        frozenset({"code-reviewer"}), "emit",
                    ),
                ),
            )
            self.assertIsNone(runtime.worker)
            self.assertIsNone(runtime.delegation_loop)
            self.assertIsNone(runtime.worker_supervisor)


if __name__ == "__main__":
    unittest.main()
