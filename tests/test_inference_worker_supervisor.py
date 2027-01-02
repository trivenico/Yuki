import threading
import unittest
from types import SimpleNamespace

from automation.inference_worker_supervisor import InferenceWorkerSupervisor


class FakeWorker:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def run_once(self):
        self.calls += 1
        result = self.results.pop(0) if self.results else SimpleNamespace(
            claimed=False, status="idle"
        )
        if isinstance(result, BaseException):
            raise result
        return result


class InferenceWorkerSupervisorTests(unittest.TestCase):
    def test_counts_success_failure_and_lease_loss(self):
        stop = threading.Event()
        worker = FakeWorker([
            SimpleNamespace(claimed=True, job_id="job-1", status="succeeded"),
            SimpleNamespace(
                claimed=True, job_id="job-2", status="failed",
                error_code="provider_failed",
            ),
            SimpleNamespace(
                claimed=True, job_id="job-3", status="lease_lost",
                error_code="lease_lost",
            ),
            SimpleNamespace(claimed=True, job_id="job-4", status="cancelled"),
        ])

        def wait(_):
            stop.set()

        stats = InferenceWorkerSupervisor(
            worker, stop_event=stop, wait=wait
        ).run_forever()
        self.assertEqual(
            (stats.claimed, stats.succeeded, stats.failed),
            (4, 1, 3),
        )
        self.assertEqual(stats.stopped_reason, "stop_requested")

    def test_device_revocation_stops_without_retry(self):
        worker = FakeWorker([PermissionError("sensitive credential detail")])
        stats = InferenceWorkerSupervisor(
            worker, wait=lambda _: None
        ).run_forever()
        self.assertEqual(stats.stopped_reason, "device_authentication_failed")
        self.assertEqual(stats.transient_errors, 0)
        self.assertEqual(worker.calls, 1)

    def test_transient_errors_use_capped_exponential_backoff(self):
        worker = FakeWorker([RuntimeError("sensitive detail")] * 3)
        delays = []
        stats = InferenceWorkerSupervisor(
            worker,
            max_consecutive_errors=3,
            error_backoff_initial=0.1,
            error_backoff_max=0.15,
            wait=delays.append,
        ).run_forever()
        self.assertEqual(stats.stopped_reason, "consecutive_error_limit")
        self.assertEqual(stats.transient_errors, 3)
        self.assertEqual(delays, [0.1, 0.15])

    def test_idle_worker_waits_and_honours_stop(self):
        stop = threading.Event()
        worker = FakeWorker([])

        def wait(_):
            stop.set()

        stats = InferenceWorkerSupervisor(
            worker, stop_event=stop, wait=wait
        ).run_forever()
        self.assertEqual(stats.idle_polls, 1)
        self.assertEqual(worker.calls, 1)

    def test_stopped_worker_exits_without_retry_or_idle_poll(self):
        worker = FakeWorker([
            SimpleNamespace(claimed=False, job_id=None, status="stopped")
        ])
        stats = InferenceWorkerSupervisor(
            worker, wait=lambda _: self.fail("stopped worker must not wait")
        ).run_forever()
        self.assertEqual(stats.stopped_reason, "worker_stopped")
        self.assertEqual(stats.claimed, 0)
        self.assertEqual(stats.idle_polls, 0)
        self.assertEqual(stats.transient_errors, 0)
        self.assertEqual(worker.calls, 1)

    def test_busy_unclaimed_worker_waits_without_counting_a_claim(self):
        stop = threading.Event()
        worker = FakeWorker([
            SimpleNamespace(claimed=False, job_id=None, status="busy")
        ])

        def wait(_):
            stop.set()

        stats = InferenceWorkerSupervisor(
            worker, stop_event=stop, wait=wait
        ).run_forever()
        self.assertEqual(stats.claimed, 0)
        self.assertEqual(stats.idle_polls, 1)
        self.assertEqual(stats.transient_errors, 0)

    def test_invalid_worker_result_counts_as_bounded_error(self):
        worker = FakeWorker([
            SimpleNamespace(claimed=True, job_id="job-1", status="unknown")
        ])
        stats = InferenceWorkerSupervisor(
            worker,
            max_consecutive_errors=1,
            wait=lambda _: None,
        ).run_forever()
        self.assertEqual(stats.transient_errors, 1)
        self.assertEqual(stats.stopped_reason, "consecutive_error_limit")

    def test_repeated_invalid_results_cannot_reset_error_limit(self):
        class InvalidWorker:
            def __init__(self):
                self.calls = 0

            def run_once(self):
                self.calls += 1
                return SimpleNamespace(
                    claimed=True, job_id="job-1", status="unknown"
                )

        stop = threading.Event()
        worker = InvalidWorker()
        delays = []
        stats = InferenceWorkerSupervisor(
            worker,
            stop_event=stop,
            max_consecutive_errors=2,
            error_backoff_initial=0.05,
            error_backoff_max=0.1,
            wait=delays.append,
        ).run_forever()

        self.assertEqual(stats.transient_errors, 2)
        self.assertEqual(stats.stopped_reason, "consecutive_error_limit")
        self.assertEqual(worker.calls, 2)
        self.assertEqual(delays, [0.05])

    def test_rejects_inconsistent_unclaimed_outcomes(self):
        invalid = [
            SimpleNamespace(claimed=False, job_id=None, status="succeeded"),
            SimpleNamespace(claimed=False, job_id="job-1", status="idle"),
            SimpleNamespace(claimed=False, job_id=None, status="unknown"),
            SimpleNamespace(claimed=False, job_id=None, status="idle", error_code="unexpected"),
        ]
        for result in invalid:
            with self.subTest(result=result):
                worker = FakeWorker([result])
                stats = InferenceWorkerSupervisor(
                    worker,
                    max_consecutive_errors=1,
                    wait=lambda _: None,
                ).run_forever()
                self.assertEqual(stats.transient_errors, 1)
                self.assertEqual(stats.idle_polls, 0)
                self.assertEqual(stats.stopped_reason, "consecutive_error_limit")

    def test_rejects_claimed_outcomes_without_valid_job_identity(self):
        invalid = [
            SimpleNamespace(claimed=True, job_id=None, status="succeeded"),
            SimpleNamespace(claimed=True, job_id=" ", status="failed"),
            SimpleNamespace(claimed=True, job_id="job-1", status="idle"),
            SimpleNamespace(claimed=True, job_id="job-1", status="failed", error_code="bad\ncode"),
        ]
        for result in invalid:
            with self.subTest(result=result):
                worker = FakeWorker([result])
                stats = InferenceWorkerSupervisor(
                    worker,
                    max_consecutive_errors=1,
                    wait=lambda _: None,
                ).run_forever()
                self.assertEqual(stats.transient_errors, 1)
                self.assertEqual(stats.claimed, 0)
                self.assertEqual(stats.stopped_reason, "consecutive_error_limit")

    def test_rejects_contradictory_terminal_error_metadata(self):
        invalid = [
            SimpleNamespace(
                claimed=True, job_id="job-1", status="succeeded",
                error_code="unexpected_failure",
            ),
            SimpleNamespace(
                claimed=True, job_id="job-2", status="failed",
                error_code=None,
            ),
            SimpleNamespace(
                claimed=True, job_id="job-3", status="lease_lost",
                error_code=None,
            ),
        ]
        for result in invalid:
            with self.subTest(result=result):
                worker = FakeWorker([result])
                stats = InferenceWorkerSupervisor(
                    worker,
                    max_consecutive_errors=1,
                    wait=lambda _: None,
                ).run_forever()
                self.assertEqual(stats.transient_errors, 1)
                self.assertEqual(stats.claimed, 0)
                self.assertEqual(stats.stopped_reason, "consecutive_error_limit")

    def test_cancelled_outcome_allows_optional_error_metadata(self):
        for error_code in (None, "owner_cancelled"):
            with self.subTest(error_code=error_code):
                stop = threading.Event()
                worker = FakeWorker([
                    SimpleNamespace(
                        claimed=True, job_id="job-cancelled",
                        status="cancelled", error_code=error_code,
                    )
                ])
                stats = InferenceWorkerSupervisor(
                    worker, stop_event=stop, wait=lambda _: stop.set()
                ).run_forever()
                self.assertEqual(stats.claimed, 1)
                self.assertEqual(stats.failed, 1)
                self.assertEqual(stats.transient_errors, 0)

    def test_worker_is_closed_after_supervisor_stops(self):
        class CloseableWorker(FakeWorker):
            def __init__(self, results):
                super().__init__(results)
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        stop = threading.Event()
        worker = CloseableWorker([])
        stats = InferenceWorkerSupervisor(
            worker, stop_event=stop, wait=lambda _: stop.set()
        ).run_forever()
        self.assertEqual(stats.stopped_reason, "stop_requested")
        self.assertEqual(worker.close_calls, 1)

    def test_worker_is_closed_after_authentication_failure(self):
        class CloseableWorker(FakeWorker):
            def __init__(self):
                super().__init__([PermissionError("sensitive")])
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        worker = CloseableWorker()
        stats = InferenceWorkerSupervisor(
            worker, wait=lambda _: None
        ).run_forever()
        self.assertEqual(stats.stopped_reason, "device_authentication_failed")
        self.assertEqual(worker.close_calls, 1)

    def test_shutdown_failure_is_reported_without_exception_details(self):
        class BrokenCloseWorker(FakeWorker):
            def close(self):
                raise RuntimeError("sensitive provider endpoint")

        messages = []
        class Logger:
            def error(self, message, *args):
                messages.append((message, args))
            def warning(self, *args):
                pass

        stop = threading.Event()
        stats = InferenceWorkerSupervisor(
            BrokenCloseWorker([]), stop_event=stop,
            wait=lambda _: stop.set(), logger=Logger(),
        ).run_forever()
        self.assertEqual(stats.stopped_reason, "worker_shutdown_failed")
        self.assertEqual(stats.transient_errors, 1)
        self.assertTrue(messages)
        self.assertNotIn("sensitive provider endpoint", repr(messages))


    def test_worker_is_closed_when_supervisor_is_interrupted(self):
        class InterruptedWorker(FakeWorker):
            def __init__(self):
                super().__init__([])
                self.close_calls = 0

            def run_once(self):
                raise KeyboardInterrupt()

            def close(self):
                self.close_calls += 1

        worker = InterruptedWorker()
        supervisor = InferenceWorkerSupervisor(worker, wait=lambda _: None)
        with self.assertRaises(KeyboardInterrupt):
            supervisor.run_forever()
        self.assertEqual(worker.close_calls, 1)

    def test_stop_event_without_wait_is_rejected_when_no_wait_override(self):
        class IsSetOnly:
            def is_set(self):
                return False

        with self.assertRaisesRegex(TypeError, "stop_event_must_provide_wait"):
            InferenceWorkerSupervisor(FakeWorker([]), stop_event=IsSetOnly())

    def test_rejects_non_finite_or_unbounded_configuration(self):
        for value in (float("nan"), float("inf"), True, 0.01, 61):
            with self.subTest(value=value), self.assertRaises(ValueError):
                InferenceWorkerSupervisor(FakeWorker([]), idle_interval=value)
        with self.assertRaisesRegex(ValueError, "invalid_idle_interval"):
            InferenceWorkerSupervisor(FakeWorker([]), idle_interval=1 << 10000)
        with self.assertRaises(ValueError):
            InferenceWorkerSupervisor(
                FakeWorker([]), error_backoff_initial=2, error_backoff_max=1
            )
        with self.assertRaises(ValueError):
            InferenceWorkerSupervisor(FakeWorker([]), max_consecutive_errors=0)


if __name__ == "__main__":
    unittest.main()
