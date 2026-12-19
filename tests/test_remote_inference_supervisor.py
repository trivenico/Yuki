import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from automation.local_inference_worker import LocalInferenceWorker
from automation.remote_inference_supervisor import RemoteInferenceSupervisor


class RemoteInferenceSupervisorTests(unittest.TestCase):
    def worker(self, run_once):
        worker = Mock(spec=LocalInferenceWorker)
        worker.run_once.side_effect = run_once
        return worker

    def test_starts_only_when_explicit_and_stops_gracefully(self):
        entered = threading.Event()
        release = threading.Event()

        def run_once():
            entered.set()
            release.wait(2)
            return SimpleNamespace(claimed=False, job_id=None, status="idle")

        worker = self.worker(run_once)
        supervisor = RemoteInferenceSupervisor(worker, idle_interval_seconds=0.1)
        self.assertFalse(supervisor.running)
        supervisor.start()
        self.assertTrue(entered.wait(1))
        self.assertFalse(supervisor.stop(timeout=0.01))
        release.set()
        self.assertTrue(supervisor.stop(timeout=1))
        self.assertEqual(supervisor.health.status, "stopped")

    def test_rejects_duplicate_start_while_running(self):
        entered = threading.Event()
        release = threading.Event()

        def run_once():
            entered.set()
            release.wait(2)
            return SimpleNamespace(claimed=False, job_id=None, status="idle")

        supervisor = RemoteInferenceSupervisor(self.worker(run_once))
        supervisor.start()
        self.assertTrue(entered.wait(1))
        with self.assertRaisesRegex(RuntimeError, "already_running"):
            supervisor.start()
        release.set()
        self.assertTrue(supervisor.stop(timeout=1))

    def test_revocation_is_terminal_and_never_retried(self):
        worker = self.worker(PermissionError("secret token"))
        supervisor = RemoteInferenceSupervisor(worker, idle_interval_seconds=0.1)
        supervisor.start()
        for _ in range(100):
            if not supervisor.running:
                break
            time.sleep(0.01)
        self.assertEqual(supervisor.health.status, "revoked")
        self.assertEqual(supervisor.health.last_error_code, "device_authentication_failed")
        worker.run_once.assert_called_once()

    def test_consecutive_failures_trip_bounded_circuit_breaker(self):
        worker = self.worker(RuntimeError("secret prompt and endpoint"))
        supervisor = RemoteInferenceSupervisor(
            worker, error_backoff_initial_seconds=0.1,
            error_backoff_max_seconds=0.1, max_consecutive_errors=2,
        )
        supervisor.start()
        for _ in range(100):
            if not supervisor.running:
                break
            time.sleep(0.01)
        self.assertEqual(supervisor.health.status, "failed")
        self.assertEqual(supervisor.health.consecutive_errors, 2)
        self.assertEqual(supervisor.health.last_error_code, "worker_cycle_failed")
        self.assertNotIn("secret", repr(supervisor.health))
        self.assertEqual(worker.run_once.call_count, 2)

    def test_successful_jobs_are_counted_without_exposing_output(self):
        worker = self.worker(lambda: SimpleNamespace(
            claimed=True, job_id="a" * 32, status="succeeded",
        ))
        supervisor = RemoteInferenceSupervisor(worker, idle_interval_seconds=0.1)
        supervisor.start()
        for _ in range(100):
            if supervisor.health.completed_jobs:
                break
            time.sleep(0.01)
        self.assertEqual(supervisor.health.completed_jobs, 1)
        self.assertEqual(supervisor.health.last_job_id, "a" * 32)
        self.assertTrue(supervisor.stop(timeout=1))

    def test_session_authorization_failure_is_terminal_and_prevents_claim(self):
        worker = self.worker(lambda: SimpleNamespace(claimed=False, job_id=None, status="idle"))
        supervisor = RemoteInferenceSupervisor(worker, authorization_check=lambda: False)
        supervisor.start()
        for _ in range(100):
            if not supervisor.running:
                break
            time.sleep(0.01)
        self.assertEqual(supervisor.health.status, "session_expired")
        worker.run_once.assert_not_called()

    def test_authorization_callback_exception_fails_closed(self):
        worker = self.worker(lambda: SimpleNamespace(claimed=False, job_id=None, status="idle"))
        def broken_authorization():
            raise RuntimeError("session backend unavailable")
        supervisor = RemoteInferenceSupervisor(worker, authorization_check=broken_authorization)
        supervisor.start()
        for _ in range(100):
            if not supervisor.running:
                break
            time.sleep(0.01)
        self.assertEqual(supervisor.health.status, "session_expired")
        worker.run_once.assert_not_called()

    def test_validates_backoff_and_join_timeout(self):
        with self.assertRaises(ValueError):
            RemoteInferenceSupervisor(self.worker(Mock()), error_backoff_initial_seconds=2,
                                      error_backoff_max_seconds=1)
        supervisor = RemoteInferenceSupervisor(self.worker(Mock()))
        with self.assertRaises(ValueError):
            supervisor.stop(timeout=-1)


if __name__ == "__main__":
    unittest.main()
