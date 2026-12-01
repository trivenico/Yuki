import tempfile
import unittest
from threading import Event, Thread
from pathlib import Path
from unittest.mock import Mock, patch

from automation.registered_specialist_worker import RegisteredSpecialistWorker
from automation.specialist_worker import SpecialistTaskWorker
from automation.specialist_worker_supervisor import SpecialistWorkerSupervisor
from automation.worker_registry import WorkerRegistry


class SpecialistWorkerSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.registry = WorkerRegistry(str(Path(self.tmp.name) / "workers.sqlite3"))

    def make_registered(self, worker_id):
        worker = object.__new__(SpecialistTaskWorker)
        worker.worker_id = worker_id
        worker.run_once = Mock(return_value=None)
        return RegisteredSpecialistWorker(worker, self.registry)

    def test_supervisor_registers_workers_and_closes_sessions_on_shutdown(self):
        first = self.make_registered("specialist-a")
        second = self.make_registered("specialist-b")
        supervisor = SpecialistWorkerSupervisor(
            [first, second], idle_sleep_seconds=0.01,
        )
        first.worker.run_once.side_effect = lambda: supervisor.request_shutdown()
        supervisor.run_until_shutdown()
        self.assertTrue(first.health_snapshot()["closed"])
        self.assertTrue(second.health_snapshot()["closed"])
        records = {item.worker_id: item.status for item in self.registry.list_workers()}
        self.assertEqual(records, {"specialist-a": "stopped", "specialist-b": "stopped"})

    def test_request_shutdown_fences_sessions_before_active_run_returns(self):
        worker = self.make_registered("specialist-active-shutdown")
        supervisor = SpecialistWorkerSupervisor([worker])
        observations = []

        def active_run():
            supervisor.request_shutdown()
            observations.append(worker.health_snapshot()["closed"])
            return None

        worker.worker.run_once.side_effect = active_run
        supervisor.run_until_shutdown()

        self.assertEqual(observations, [True])
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")

    def test_concurrent_shutdown_callers_wait_for_all_session_fences(self):
        first = self.make_registered("specialist-shutdown-first")
        second = self.make_registered("specialist-shutdown-second")
        supervisor = SpecialistWorkerSupervisor([first, second])
        entered_close = Event()
        release_close = Event()
        second_returned = Event()
        original_close = first.close

        def blocked_close():
            entered_close.set()
            if not release_close.wait(2):
                raise RuntimeError("test close release timed out")
            original_close()

        first.close = blocked_close
        errors = []

        def request_shutdown():
            try:
                supervisor.request_shutdown()
            except Exception as exc:
                errors.append(exc)

        first_caller = Thread(target=request_shutdown)
        first_caller.start()
        self.assertTrue(entered_close.wait(2))

        def second_request():
            request_shutdown()
            second_returned.set()

        second_caller = Thread(target=second_request)
        second_caller.start()
        self.assertFalse(second_returned.wait(0.05))
        release_close.set()
        first_caller.join(2)
        second_caller.join(2)

        self.assertFalse(first_caller.is_alive())
        self.assertFalse(second_caller.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(second_returned.is_set())
        records = {item.worker_id: item.status for item in self.registry.list_workers()}
        self.assertEqual(
            records,
            {"specialist-shutdown-first": "stopped", "specialist-shutdown-second": "stopped"},
        )

    def test_startup_failure_after_registration_closes_unrecorded_adapter(self):
        first = self.make_registered("specialist-startup-first")
        second = self.make_registered("specialist-startup-interrupted")
        supervisor = SpecialistWorkerSupervisor([first, second])
        original_start = second.start

        def register_then_interrupt():
            original_start()
            raise RuntimeError("simulated interruption after registration")

        second.start = register_then_interrupt
        with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
            supervisor.run_until_shutdown()

        self.assertTrue(first.health_snapshot()["closed"])
        self.assertTrue(second.health_snapshot()["closed"])
        records = {item.worker_id: item.status for item in self.registry.list_workers()}
        self.assertEqual(
            records,
            {
                "specialist-startup-first": "stopped",
                "specialist-startup-interrupted": "stopped",
            },
        )

    def test_supervisor_invokes_explicit_recovery_callback(self):
        worker = self.make_registered("specialist-recovery")
        recovered = [{"task_id": "expired-task"}]
        calls = []
        supervisor = SpecialistWorkerSupervisor(
            [worker],
            recovery_callback=lambda: calls.append("recover") or recovered,
            recovery_interval_seconds=0.1,
        )
        worker.worker.run_once.side_effect = lambda: supervisor.request_shutdown()
        supervisor.run_until_shutdown()
        self.assertEqual(calls, ["recover"])
        self.assertEqual(supervisor.last_recovery_count, 1)
        self.assertTrue(worker.health_snapshot()["closed"])

    def test_supervisor_rejects_invalid_recovery_callback_result_and_closes_workers(self):
        worker = self.make_registered("specialist-recovery-failure")
        supervisor = SpecialistWorkerSupervisor(
            [worker], recovery_callback=lambda: "not-a-task-list",
        )
        with self.assertRaisesRegex(TypeError, "list or tuple"):
            supervisor.run_until_shutdown()
        self.assertTrue(worker.health_snapshot()["closed"])
        snapshot = supervisor.health_snapshot()
        self.assertEqual(snapshot["recovery_state"], "failed")
        self.assertEqual(snapshot["last_recovery_error"], "TypeError")

    def test_recovery_attempt_metadata_preserves_last_success_after_failure(self):
        worker = self.make_registered("specialist-recovery-metadata")
        calls = []

        def recover():
            calls.append("attempt")
            if len(calls) == 1:
                return [{"task_id": "recovered"}]
            raise OSError("private storage detail")

        supervisor = SpecialistWorkerSupervisor(
            [worker],
            recovery_callback=recover,
            recovery_interval_seconds=0.1,
        )

        with patch(
            "automation.specialist_worker_supervisor.monotonic",
            side_effect=[10.0, 10.0, 11.0],
        ):
            supervisor._run_recovery_if_due()
            successful = supervisor.health_snapshot()
            with self.assertRaisesRegex(OSError, "private storage detail"):
                supervisor._run_recovery_if_due()

        failed = supervisor.health_snapshot()
        self.assertEqual(failed["recovery_state"], "failed")
        self.assertEqual(failed["recovery_interval_seconds"], 0.1)
        self.assertEqual(failed["recovery_attempt_count"], 2)
        self.assertEqual(failed["last_recovery_count"], 1)
        self.assertEqual(
            failed["last_recovery_succeeded_at"],
            successful["last_recovery_succeeded_at"],
        )
        self.assertIsNotNone(failed["last_recovery_attempt_at"])
        self.assertEqual(failed["last_recovery_error"], "OSError")

    def test_shutdown_prevents_a_new_recovery_attempt(self):
        worker = self.make_registered("specialist-recovery-after-shutdown")
        calls = []
        supervisor = SpecialistWorkerSupervisor(
            [worker],
            recovery_callback=lambda: calls.append("recover") or [],
        )

        supervisor.request_shutdown()
        supervisor._run_recovery_if_due()

        snapshot = supervisor.health_snapshot()
        self.assertEqual(calls, [])
        self.assertEqual(snapshot["recovery_state"], "idle")
        self.assertEqual(snapshot["recovery_attempt_count"], 0)
        self.assertIsNone(snapshot["last_recovery_attempt_at"])
        self.assertIsNone(snapshot["last_recovery_succeeded_at"])

    def test_supervisor_exposes_recovery_callback_exception(self):
        worker = self.make_registered("specialist-recovery-exception")

        def fail_recovery():
            raise OSError("private storage detail")

        supervisor = SpecialistWorkerSupervisor(
            [worker], recovery_callback=fail_recovery,
        )
        with self.assertRaisesRegex(OSError, "private storage detail"):
            supervisor.run_until_shutdown()

        snapshot = supervisor.health_snapshot()
        self.assertEqual(snapshot["recovery_state"], "failed")
        self.assertEqual(snapshot["last_recovery_error"], "OSError")
        self.assertEqual(snapshot["last_recovery_count"], 0)
        self.assertEqual(snapshot["lifecycle_state"], "closed")
        # Preserve the terminal recovery failure instead of reporting a clean stop.
        self.assertEqual(snapshot["health_state"], "degraded")
        self.assertTrue(snapshot["closed"])
        self.assertTrue(worker.health_snapshot()["closed"])

    def test_health_snapshot_tracks_inflight_recovery_during_shutdown(self):
        worker = self.make_registered("specialist-recovery-inflight")
        recovery_entered = Event()
        release_recovery = Event()
        run_errors = []

        def blocked_recovery():
            recovery_entered.set()
            if not release_recovery.wait(2):
                raise RuntimeError("test recovery release timed out")
            return []

        supervisor = SpecialistWorkerSupervisor(
            [worker], recovery_callback=blocked_recovery,
        )

        def run_supervisor():
            try:
                supervisor.run_until_shutdown()
            except Exception as exc:
                run_errors.append(exc)

        run_thread = Thread(target=run_supervisor)
        run_thread.start()
        self.assertTrue(recovery_entered.wait(2))

        running = supervisor.health_snapshot()
        self.assertEqual(running["recovery_state"], "running")
        self.assertEqual(running["health_state"], "healthy")

        supervisor.request_shutdown()
        shutting_down = supervisor.health_snapshot()
        self.assertEqual(shutting_down["lifecycle_state"], "shutdown_requested")
        self.assertEqual(shutting_down["health_state"], "shutting_down")
        self.assertEqual(shutting_down["recovery_state"], "running")
        self.assertTrue(run_thread.is_alive())

        release_recovery.set()
        run_thread.join(2)
        self.assertFalse(run_thread.is_alive())
        self.assertEqual(run_errors, [])
        stopped = supervisor.health_snapshot()
        self.assertEqual(stopped["recovery_state"], "succeeded")
        self.assertEqual(stopped["health_state"], "stopped")
        self.assertEqual(stopped["lifecycle_state"], "closed")

    def test_supervisor_recovery_configuration_is_validated(self):
        worker = self.make_registered("specialist-recovery-config")
        with self.assertRaises(TypeError):
            SpecialistWorkerSupervisor([worker], recovery_callback="not-callable")
        with self.assertRaises(ValueError):
            SpecialistWorkerSupervisor([worker], recovery_interval_seconds=0)

    def test_duplicate_worker_ids_rejected(self):
        first = self.make_registered("same-worker")
        second = self.make_registered("same-worker")
        with self.assertRaises(ValueError):
            SpecialistWorkerSupervisor([first, second])

    def test_supervisor_retries_worker_cleanup_after_initial_failure(self):
        worker = self.make_registered("specialist-retry-close")
        original_close = worker.close
        calls = []

        def fail_once():
            calls.append("close")
            if len(calls) == 1:
                raise RuntimeError("simulated heartbeat join timeout")
            original_close()

        worker.close = fail_once
        supervisor = SpecialistWorkerSupervisor([worker])
        with self.assertRaisesRegex(RuntimeError, "failed to shut down"):
            supervisor.close()
        supervisor.close()
        self.assertEqual(calls, ["close", "close"])
        self.assertTrue(worker.health_snapshot()["closed"])
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")

    def test_health_snapshot_marks_dead_heartbeat_and_registry_failures(self):
        worker = self.make_registered("specialist-health-degraded")
        supervisor = SpecialistWorkerSupervisor([worker])

        worker.health_snapshot = Mock(return_value={
            "worker_id": "specialist-health-degraded",
            "registered": True,
            "heartbeat_thread_alive": False,
            "heartbeat_in_progress": False,
            "registry_error": "worker_session_lost",
            "shutdown_pending": False,
            "closed": False,
        })
        snapshot = supervisor.health_snapshot()
        self.assertEqual(snapshot["health_state"], "unhealthy")
        self.assertEqual(snapshot["registered_worker_count"], 1)
        self.assertEqual(snapshot["heartbeat_thread_alive_count"], 0)
        self.assertEqual(snapshot["registry_error_worker_count"], 1)

        worker.health_snapshot = Mock(return_value={
            "worker_id": "specialist-health-degraded",
            "registered": True,
            "heartbeat_thread_alive": True,
            "heartbeat_in_progress": False,
            "registry_error": "worker_registry_unavailable",
            "shutdown_pending": False,
            "closed": False,
        })
        snapshot = supervisor.health_snapshot()
        self.assertEqual(snapshot["health_state"], "degraded")

    def test_health_snapshot_reports_partial_shutdown_until_retry_completes(self):
        worker = self.make_registered("specialist-health-shutdown")
        worker.start()
        original_set_status = self.registry.set_status
        failed = []

        def fail_stopping_once(worker_id, *, session_token, status):
            if status == "stopping" and not failed:
                failed.append(status)
                raise RuntimeError("simulated registry write failure")
            return original_set_status(
                worker_id, session_token=session_token, status=status,
            )

        supervisor = SpecialistWorkerSupervisor([worker])
        with patch.object(self.registry, "set_status", side_effect=fail_stopping_once):
            with self.assertRaisesRegex(RuntimeError, "could not be fenced"):
                supervisor.close()

            pending = supervisor.health_snapshot()
            self.assertEqual(pending["lifecycle_state"], "shutdown_pending")
            self.assertEqual(pending["shutdown_pending_worker_count"], 1)
            self.assertEqual(pending["registered_worker_count"], 0)
            self.assertTrue(pending["workers"][0]["closed"])
            self.assertTrue(pending["workers"][0]["shutdown_pending"])

            supervisor.close()
            completed = supervisor.health_snapshot()
            self.assertEqual(completed["lifecycle_state"], "closed")
            self.assertEqual(completed["shutdown_pending_worker_count"], 0)
            self.assertEqual(completed["registered_worker_count"], 0)
            self.assertFalse(completed["workers"][0]["shutdown_pending"])

        self.assertEqual(self.registry.list_workers()[0].status, "stopped")

    def test_run_cleanup_failure_can_be_retried_after_supervisor_is_closed(self):
        worker = self.make_registered("specialist-run-cleanup-retry")
        supervisor = SpecialistWorkerSupervisor([worker])
        original_close = worker.close
        calls = []

        def fail_once():
            calls.append("close")
            if len(calls) == 1:
                raise RuntimeError("simulated shutdown persistence failure")
            original_close()

        worker.close = fail_once
        def end_loop_without_fencing():
            supervisor._shutdown.set()
            return None

        worker.worker.run_once.side_effect = end_loop_without_fencing

        with self.assertRaisesRegex(RuntimeError, "failed to shut down"):
            supervisor.run_until_shutdown()

        self.assertTrue(supervisor._closed)
        self.assertFalse(worker.health_snapshot()["closed"])
        self.assertEqual(self.registry.list_workers()[0].status, "active")

        supervisor.close()

        self.assertTrue(worker.health_snapshot()["closed"])
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertGreaterEqual(len(calls), 2)

    def test_worker_error_is_preserved_when_shutdown_cleanup_also_fails(self):
        worker = self.make_registered("specialist-primary-error")
        supervisor = SpecialistWorkerSupervisor([worker])
        original_close = worker.close
        calls = []

        def fail_cleanup_once():
            calls.append("close")
            if len(calls) == 1:
                raise RuntimeError("simulated heartbeat cleanup failure")
            original_close()

        worker.close = fail_cleanup_once
        worker.worker.run_once.side_effect = ValueError("simulated worker execution failure")

        with self.assertRaisesRegex(ValueError, "worker execution failure") as raised:
            supervisor.run_until_shutdown()

        self.assertTrue(supervisor._closed)
        self.assertEqual(self.registry.list_workers()[0].status, "active")
        if hasattr(raised.exception, "__notes__"):
            self.assertTrue(any(
                "failed to shut down" in note for note in raised.exception.__notes__
            ))

        supervisor.close()

        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertGreaterEqual(len(calls), 2)

    def test_close_fences_active_worker_but_run_loop_owner_must_join(self):
        worker = self.make_registered("specialist-active-close")
        supervisor = SpecialistWorkerSupervisor([worker])
        handler_entered = Event()
        release_handler = Event()
        run_errors = []

        def blocked_run():
            handler_entered.set()
            if not release_handler.wait(2):
                raise RuntimeError("test handler release timed out")
            return None

        worker.worker.run_once.side_effect = blocked_run

        def run_supervisor():
            try:
                supervisor.run_until_shutdown()
            except Exception as exc:
                run_errors.append(exc)

        run_thread = Thread(target=run_supervisor)
        run_thread.start()
        self.assertTrue(handler_entered.wait(2))

        supervisor.close()

        self.assertTrue(worker.health_snapshot()["closed"])
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertTrue(run_thread.is_alive())

        release_handler.set()
        run_thread.join(2)

        self.assertFalse(run_thread.is_alive())
        self.assertEqual(run_errors, [])
        self.assertTrue(supervisor._closed)

    def test_supervisor_can_be_closed_before_run(self):
        worker = self.make_registered("specialist-a")
        supervisor = SpecialistWorkerSupervisor([worker])
        supervisor.close()
        with self.assertRaises(RuntimeError):
            supervisor.run_until_shutdown()
        self.assertTrue(worker.health_snapshot()["closed"])


if __name__ == "__main__":
    unittest.main()
