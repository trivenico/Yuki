import tempfile
import time
import unittest
from threading import Event, Thread
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from automation.specialist_worker import SpecialistTaskWorker
from automation.worker_registry import WorkerRegistry, WorkerSessionError
from automation.workflow_store import WorkflowRunStore, WorkflowTransitionError
from automation.registered_specialist_worker import RegisteredSpecialistWorker


def make_worker():
    worker = object.__new__(SpecialistTaskWorker)
    worker.worker_id = "specialist-1"
    worker.run_once = Mock(return_value="task-result")
    worker.run_concurrently = Mock(return_value=("batch-result",))
    return worker


class RegisteredSpecialistWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.registry = WorkerRegistry(str(Path(self.tmp.name) / "workers.sqlite3"))
        self.worker = make_worker()

    def test_shared_database_check_uses_filesystem_identity(self):
        self.worker.runtime = SimpleNamespace(
            store=SimpleNamespace(database_path="alternate-spelling.sqlite3"),
        )
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        with patch("automation.registered_specialist_worker.os.path.samefile", return_value=True) as samefile:
            registered.start()
        samefile.assert_called_once_with(
            "alternate-spelling.sqlite3", self.registry.database_path,
        )
        registered.close()

    def test_start_rejects_distinct_database_files(self):
        other_database = str(Path(self.tmp.name) / "other.sqlite3")
        WorkflowRunStore(other_database)
        self.worker.runtime = SimpleNamespace(
            store=SimpleNamespace(database_path=other_database),
        )
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        with self.assertRaisesRegex(RuntimeError, "must share one SQLite database"):
            registered.start()
        self.assertEqual(self.registry.list_workers(), [])

    def test_close_waits_for_startup_registration_then_stops_session(self):
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        original_register = self.registry.register
        original_set_status = self.registry.set_status
        registration_entered = Event()
        release_registration = Event()
        close_finished = Event()
        errors = []
        statuses = []

        def blocked_register(worker_id, *, metadata=None):
            registration_entered.set()
            if not release_registration.wait(2):
                raise RuntimeError("test registration release timed out")
            return original_register(worker_id, metadata=metadata)

        def record_status(worker_id, *, session_token, status):
            statuses.append(status)
            return original_set_status(
                worker_id, session_token=session_token, status=status,
            )

        def start_worker():
            try:
                registered.start()
            except Exception as exc:
                errors.append(exc)

        def close_worker():
            try:
                registered.close()
            except Exception as exc:
                errors.append(exc)
            finally:
                close_finished.set()

        with patch.object(self.registry, "register", side_effect=blocked_register), \
             patch.object(self.registry, "set_status", side_effect=record_status):
            starter = Thread(target=start_worker)
            closer = Thread(target=close_worker)
            starter.start()
            self.assertTrue(registration_entered.wait(2))
            closer.start()
            time.sleep(0.05)
            self.assertFalse(close_finished.is_set())
            self.assertEqual(statuses, [])

            release_registration.set()
            starter.join(timeout=2)
            closer.join(timeout=2)

        self.assertFalse(starter.is_alive())
        self.assertFalse(closer.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(statuses, ["stopping", "stopped"])
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertTrue(registered.health_snapshot()["closed"])

    def test_start_registers_and_heartbeat_updates_health(self):
        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, heartbeat_interval=0.1,
            metadata={"role": "research"},
        )
        self.addCleanup(registered.close)
        registered.start()
        time.sleep(0.15)
        health = registered.health_snapshot()
        self.assertTrue(health["registered"])
        self.assertIsNotNone(health["last_registry_heartbeat"])
        records = self.registry.list_workers()
        self.assertEqual(records[0].metadata, {"role": "research", "capabilities": [], "worker_type": "specialist"})
        self.assertEqual(records[0].status, "active")

    def test_lost_session_exposes_dead_heartbeat_even_while_registered(self):
        heartbeat_failed = Event()

        def lose_session(_worker_id, *, session_token):
            heartbeat_failed.set()
            raise WorkerSessionError("session expired")

        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, heartbeat_interval=0.1,
        )
        with patch.object(self.registry, "heartbeat", side_effect=lose_session):
            registered.start()
            self.assertTrue(heartbeat_failed.wait(2))
            thread = registered._thread
            self.assertIsNotNone(thread)
            thread.join(timeout=2)

        health = registered.health_snapshot()
        self.assertTrue(health["registered"])
        self.assertFalse(health["heartbeat_thread_alive"])
        self.assertEqual(health["registry_error"], "worker_session_lost")
        registered.close()

    def test_transient_registry_failure_is_reported_then_cleared_after_recovery(self):
        failed_heartbeat = Event()
        recovered_heartbeat = Event()
        original_heartbeat = self.registry.heartbeat
        calls = []

        def fail_once_then_recover(worker_id, *, session_token):
            calls.append(True)
            if len(calls) == 1:
                failed_heartbeat.set()
                raise OSError("database temporarily unavailable")
            result = original_heartbeat(worker_id, session_token=session_token)
            recovered_heartbeat.set()
            return result

        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, heartbeat_interval=0.1,
        )
        with patch.object(
            self.registry, "heartbeat", side_effect=fail_once_then_recover,
        ):
            registered.start()
            self.assertTrue(failed_heartbeat.wait(2))
            degraded = registered.health_snapshot()
            self.assertTrue(degraded["registered"])
            self.assertTrue(degraded["heartbeat_thread_alive"])
            self.assertEqual(
                degraded["registry_error"], "worker_registry_unavailable",
            )

            self.assertTrue(recovered_heartbeat.wait(2))
            recovered = registered.health_snapshot()
            self.assertTrue(recovered["heartbeat_thread_alive"])
            self.assertIsNone(recovered["registry_error"])
            self.assertIsNotNone(recovered["last_registry_heartbeat"])
            registered.close()

    def test_registry_advertises_only_explicit_handler_capability_grants(self):
        self.worker.handler_capabilities = {
            "research-agent": frozenset({"research", "summarize"}),
            "review-agent": frozenset({"code-review"}),
        }
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        self.addCleanup(registered.close)
        registered.start()
        metadata = self.registry.list_workers()[0].metadata
        self.assertEqual(metadata["capabilities"], ["code-review", "research", "summarize"])
        self.assertEqual(metadata["worker_type"], "specialist")

    def test_worker_metadata_cannot_overstate_handler_capability_grants(self):
        self.worker.handler_capabilities = {"research-agent": frozenset({"research"})}
        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, metadata={"capabilities": ["browser"]},
        )
        with self.assertRaisesRegex(ValueError, "must match configured handler grants"):
            registered.start()
        self.assertEqual(self.registry.list_workers(), [])

    def test_run_once_starts_registry_before_delegating(self):
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        self.addCleanup(registered.close)
        self.assertEqual(registered.run_once(), "task-result")
        self.worker.run_once.assert_called_once_with()
        self.assertTrue(registered.health_snapshot()["registered"])

    def test_completed_background_task_is_forwarded_to_learning_observer(self):
        from types import SimpleNamespace

        task = SimpleNamespace(state="completed", owner_id="owner-a")
        self.worker.run_once.return_value = task
        observed = []
        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, learning_observer=observed.append,
        )
        self.addCleanup(registered.close)
        self.assertIs(registered.run_once(), task)
        self.assertEqual(observed, [task])

    def test_learning_observer_failure_does_not_change_committed_task(self):
        from types import SimpleNamespace

        task = SimpleNamespace(state="completed", owner_id="owner-a")
        self.worker.run_once.return_value = task

        def broken_observer(_task):
            raise OSError("private memory backend detail")

        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, learning_observer=broken_observer,
        )
        self.addCleanup(registered.close)
        self.assertIs(registered.run_once(), task)
        self.assertEqual(
            registered.health_snapshot()["learning_observer_error"],
            "learning_observer_failed",
        )

    def test_concurrent_background_results_are_forwarded_after_completion(self):
        from types import SimpleNamespace

        tasks = (
            SimpleNamespace(state="completed", owner_id="owner-a"),
            SimpleNamespace(state="failed", owner_id="owner-a"),
        )
        self.worker.run_concurrently.return_value = tasks
        observed = []
        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, learning_observer=observed.append,
        )
        self.addCleanup(registered.close)
        self.assertEqual(registered.run_concurrently(), tasks)
        self.assertEqual(observed, [tasks[0]])

    def test_close_marks_stopped_and_is_idempotent(self):
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        registered.start()
        registered.close()
        registered.close()
        self.assertTrue(registered.health_snapshot()["closed"])
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")

    def test_shutdown_retains_revoked_credentials_so_racing_claim_fails_closed(self):
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        registered.start()
        session = self.worker._registry_session
        self.assertIsNotNone(session)

        registered.close()

        # The wrapper's closed flag blocks new calls, while an in-flight
        # SpecialistTaskWorker claim must still present the stale token.
        self.assertEqual(self.worker._registry_session, session)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            self.worker._registry_session_guard()
        store = WorkflowRunStore(self.registry.database_path)
        with self.assertRaises(WorkflowTransitionError):
            store.claim_next(worker_id="specialist-1", worker_session=session)
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")

    def test_replaced_session_fails_closed_before_new_claims(self):
        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, heartbeat_interval=0.1,
        )
        registered.start()
        self.registry.register("specialist-1")
        time.sleep(0.15)
        with self.assertRaises(RuntimeError):
            registered.run_once()
        self.worker.run_once.assert_not_called()
        registered.close()
        self.assertEqual(self.registry.list_workers()[0].status, "active")

    def test_heartbeat_thread_start_failure_closes_registered_session(self):
        class BrokenThread:
            def __init__(self, **kwargs):
                pass
            def start(self):
                raise RuntimeError("thread start failed")

        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        with patch("automation.registered_specialist_worker.Thread", BrokenThread):
            with self.assertRaisesRegex(RuntimeError, "thread start failed"):
                registered.start()
        self.assertIsNone(self.worker._registry_session)
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")

    def test_startup_cleanup_failure_preserves_primary_error_and_can_be_retried(self):
        class BrokenThread:
            def __init__(self, **kwargs):
                pass
            def start(self):
                raise RuntimeError("thread start failed")

        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        original_set_status = self.registry.set_status
        calls = []

        def fail_first_cleanup(*args, **kwargs):
            calls.append(True)
            if len(calls) == 1:
                raise OSError("registry temporarily unavailable")
            return original_set_status(*args, **kwargs)

        with patch.object(self.registry, "set_status", side_effect=fail_first_cleanup):
            with patch("automation.registered_specialist_worker.Thread", BrokenThread):
                with self.assertRaisesRegex(RuntimeError, "thread start failed") as raised:
                    registered.start()
            self.assertTrue(registered.health_snapshot()["closed"])
            if hasattr(raised.exception, "add_note"):
                self.assertTrue(any(
                    "cleanup after heartbeat startup failure also failed: OSError" in note
                    for note in getattr(raised.exception, "__notes__", ())
                ))
            self.assertEqual(self.registry.list_workers()[0].status, "active")
            self.assertIsNotNone(self.worker._registry_session)
            self.assertIs(self.worker._registry_session_guard, registered._ensure_current_session)
            with self.assertRaisesRegex(RuntimeError, "registered worker is closed"):
                self.worker._registry_session_guard()
            registered.close()

        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertTrue(registered.health_snapshot()["closed"])

    def test_shutdown_timeout_keeps_worker_fenced_and_can_be_retried(self):
        class ControlledThread:
            def __init__(self, **_kwargs):
                self.alive = False
                self.join_calls = 0
            def start(self):
                self.alive = True
            def join(self, timeout=None):
                self.join_calls += 1
                if self.join_calls >= 2:
                    self.alive = False
            def is_alive(self):
                return self.alive

        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        with patch("automation.registered_specialist_worker.Thread", ControlledThread):
            registered.start()
            with self.assertRaisesRegex(RuntimeError, "heartbeat did not stop"):
                registered.close(join_timeout=0)
            self.assertTrue(registered.health_snapshot()["closed"])
            with self.assertRaisesRegex(RuntimeError, "closed"):
                registered.run_once()
            registered.close(join_timeout=0)

        self.assertTrue(registered.health_snapshot()["closed"])
        self.assertIsNotNone(self.worker._registry_session)
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")

    def test_inflight_heartbeat_is_joined_before_session_is_stopped(self):
        entered_heartbeat = Event()
        release_heartbeat = Event()
        original_heartbeat = self.registry.heartbeat
        heartbeat_results = []

        def blocked_heartbeat(worker_id, *, session_token):
            entered_heartbeat.set()
            if not release_heartbeat.wait(2):
                raise RuntimeError("test heartbeat release timed out")
            result = original_heartbeat(worker_id, session_token=session_token)
            heartbeat_results.append(result)
            return result

        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, heartbeat_interval=0.1,
        )
        with patch.object(self.registry, "heartbeat", side_effect=blocked_heartbeat):
            registered.start()
            self.assertTrue(entered_heartbeat.wait(2))
            blocked_health = registered.health_snapshot()
            self.assertTrue(blocked_health["heartbeat_thread_alive"])
            self.assertTrue(blocked_health["heartbeat_in_progress"])

            with self.assertRaisesRegex(RuntimeError, "heartbeat did not stop"):
                registered.close(join_timeout=0)

            self.assertTrue(registered.health_snapshot()["closed"])
            self.assertEqual(self.registry.list_workers()[0].status, "active")

            release_heartbeat.set()
            registered.close(join_timeout=2)

        self.assertEqual(len(heartbeat_results), 1)
        self.assertFalse(registered.health_snapshot()["heartbeat_in_progress"])
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertFalse(registered._thread)

    def test_heartbeat_thread_self_close_defers_registry_cleanup(self):
        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, heartbeat_interval=0.1,
        )
        original_heartbeat = self.registry.heartbeat
        original_set_status = self.registry.set_status
        self_close_errors = []
        statuses = []
        heartbeat_finished = Event()

        def self_closing_heartbeat(worker_id, *, session_token):
            try:
                registered.close()
            except RuntimeError as exc:
                self_close_errors.append(str(exc))
            result = original_heartbeat(worker_id, session_token=session_token)
            heartbeat_finished.set()
            return result

        def record_status(worker_id, *, session_token, status):
            statuses.append(status)
            return original_set_status(
                worker_id, session_token=session_token, status=status,
            )

        with patch.object(
            self.registry, "heartbeat", side_effect=self_closing_heartbeat,
        ), patch.object(self.registry, "set_status", side_effect=record_status):
            registered.start()
            self.assertTrue(heartbeat_finished.wait(2))
            thread = registered._thread
            self.assertIsNotNone(thread)
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(
                self_close_errors,
                ["worker registry heartbeat cannot close itself."],
            )
            self.assertEqual(statuses, [])
            self.assertTrue(registered.health_snapshot()["closed"])
            self.assertEqual(self.registry.list_workers()[0].status, "active")

            # The external owner can safely finish cleanup after the heartbeat
            # has returned and the thread has exited.
            registered.close()
            self.assertEqual(statuses, ["stopping", "stopped"])

        self.assertEqual(self.registry.list_workers()[0].status, "stopped")

    def test_shutdown_database_lock_failure_retains_session_for_retry(self):
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        registered.start()
        session = self.worker._registry_session
        original_set_status = self.registry.set_status
        calls = []

        def fail_first_status_write(*args, **kwargs):
            calls.append(True)
            if len(calls) == 1:
                raise sqlite3.OperationalError("database is locked")
            return original_set_status(*args, **kwargs)

        import sqlite3

        with patch.object(self.registry, "set_status", side_effect=fail_first_status_write):
            with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                registered.close()
            self.assertTrue(registered.health_snapshot()["closed"])
            self.assertEqual(self.worker._registry_session, session)
            self.assertEqual(self.registry.list_workers()[0].status, "active")
            registered.close()

        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertEqual(self.worker._registry_session, session)
        self.assertEqual(len(calls), 3)

    def test_concurrent_close_calls_serialize_registry_transitions(self):
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        registered.start()
        original_set_status = self.registry.set_status
        first_status_entered = Event()
        release_first_status = Event()
        second_caller_started = Event()
        statuses = []
        errors = []

        def blocked_status(worker_id, *, session_token, status):
            statuses.append(status)
            if len(statuses) == 1:
                first_status_entered.set()
                if not release_first_status.wait(2):
                    raise RuntimeError("test status release timed out")
            return original_set_status(
                worker_id, session_token=session_token, status=status,
            )

        def close_worker(started=None):
            if started is not None:
                started.set()
            try:
                registered.close()
            except Exception as exc:
                errors.append(exc)

        with patch.object(self.registry, "set_status", side_effect=blocked_status):
            first = Thread(target=close_worker)
            second = Thread(
                target=close_worker, kwargs={"started": second_caller_started},
            )
            first.start()
            self.assertTrue(first_status_entered.wait(2))
            second.start()
            self.assertTrue(second_caller_started.wait(2))
            time.sleep(0.05)
            self.assertEqual(statuses, ["stopping"])
            release_first_status.set()
            first.join(timeout=2)
            second.join(timeout=2)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(statuses, ["stopping", "stopped"])
        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertTrue(registered.health_snapshot()["closed"])

    def test_shutdown_retry_completes_when_stopped_write_fails(self):
        registered = RegisteredSpecialistWorker(self.worker, self.registry)
        registered.start()
        session = self.worker._registry_session
        original_set_status = self.registry.set_status
        calls = []

        def fail_stopped_once(worker_id, *, session_token, status):
            calls.append(status)
            if status == "stopped" and calls.count("stopped") == 1:
                raise sqlite3.OperationalError("database is locked")
            return original_set_status(
                worker_id, session_token=session_token, status=status,
            )

        import sqlite3

        with patch.object(self.registry, "set_status", side_effect=fail_stopped_once):
            with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                registered.close()
            pending_health = registered.health_snapshot()
            self.assertTrue(pending_health["closed"])
            self.assertTrue(pending_health["shutdown_pending"])
            self.assertEqual(pending_health["lifecycle_state"], "shutdown_pending")
            self.assertFalse(pending_health["heartbeat_thread_alive"])
            self.assertEqual(self.worker._registry_session, session)
            self.assertEqual(self.registry.list_workers()[0].status, "stopping")

            registered.close()
            completed_health = registered.health_snapshot()
            self.assertFalse(completed_health["shutdown_pending"])
            self.assertEqual(completed_health["lifecycle_state"], "closed")

        self.assertEqual(self.registry.list_workers()[0].status, "stopped")
        self.assertEqual(self.worker._registry_session, session)
        self.assertEqual(calls, ["stopping", "stopped", "stopping", "stopped"])

    def test_invalid_heartbeat_interval_rejected(self):
        for interval in (0, 60, 300):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    RegisteredSpecialistWorker(
                        self.worker, self.registry, heartbeat_interval=interval,
                    )

    def test_heartbeat_interval_stays_below_registry_stale_deadline(self):
        registered = RegisteredSpecialistWorker(
            self.worker, self.registry, heartbeat_interval=30,
        )
        self.assertEqual(registered.heartbeat_interval, 30.0)


if __name__ == "__main__":
    unittest.main()
