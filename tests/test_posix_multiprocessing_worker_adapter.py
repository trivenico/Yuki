import multiprocessing
import os
import threading
import unittest

from automation.posix_multiprocessing_worker_adapter import PosixMultiprocessingWorkerAdapter


def _child_signal_ready_and_wait(stop_event, ready_event):
    ready_event.set()
    stop_event.wait(5)


@unittest.skipUnless(
    os.name == "posix" and "fork" in multiprocessing.get_all_start_methods(),
    "POSIX fork process adapter only",
)
class PosixMultiprocessingWorkerAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = PosixMultiprocessingWorkerAdapter()
        self.processes = []

    def tearDown(self):
        for process in self.processes:
            if process.is_alive():
                process.terminate()
            process.join(2)

    def test_child_process_signals_shared_readiness_and_stops_cooperatively(self):
        stop_event = self.adapter.create_stop_event()
        ready_event = self.adapter.create_ready_event()
        process = self.adapter.start(
            lambda: _child_signal_ready_and_wait(stop_event, ready_event),
            stop_event=stop_event, ready_event=ready_event,
            worker_id="integration-worker",
        )
        self.processes.append(process)
        self.assertIsNotNone(process.pid)
        self.assertTrue(ready_event.wait(2))
        self.assertTrue(process.is_alive())
        stop_event.set()
        process.join(2)
        self.assertFalse(process.is_alive())
        self.assertEqual(process.exitcode, 0)

    def test_refuses_to_fork_from_a_multithreaded_host(self):
        stop_event = self.adapter.create_stop_event()
        ready_event = self.adapter.create_ready_event()
        errors = []

        def attempt():
            try:
                self.adapter.start(
                    lambda: None, stop_event=stop_event,
                    ready_event=ready_event, worker_id="threaded-worker",
                )
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=attempt)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], RuntimeError)
        self.assertEqual(
            str(errors[0]), "worker_process_start_requires_single_threaded_bootstrap",
        )


if __name__ == "__main__":
    unittest.main()
