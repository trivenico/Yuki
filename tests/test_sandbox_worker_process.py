import threading
import unittest

from automation.sandbox_execution_runtime import SandboxExecutionRuntime
from scripts.run_sandbox_worker import _poll_interval, run_worker


class _Engine:
    def __init__(self, recovered=0):
        self.recovered = recovered
        self.recovery_calls = 0
        self.expired_tasks = []
        self.events = []
        self.lock_acquired = False
        self.lock_released = False

    def acquire_worker_lock(self, lock_name, owner_id, *, lease_seconds):
        self.events.append(("lock", lock_name, owner_id, lease_seconds))
        self.lock_acquired = True
        return True

    def renew_worker_lock(self, lock_name, owner_id, *, lease_seconds):
        return self.lock_acquired

    def release_worker_lock(self, lock_name, owner_id):
        self.lock_released = True
        return True

    def list_expired_tasks(self, *, task_types):
        self.events.append(("list", task_types))
        return self.expired_tasks

    def recover_expired_leases(self, *, unknown_outcome_task_types=()):
        self.unknown_outcome_task_types = unknown_outcome_task_types
        self.events.append(("recover", unknown_outcome_task_types))
        self.recovery_calls += 1
        return self.recovered


class _Worker:
    def __init__(self, event, results):
        self.event = event
        self.results = list(results)
        self.calls = 0
        self.worker_id = "test-worker"

    def run_once(self, *, lease_seconds):
        assert lease_seconds == 180
        self.calls += 1
        result = self.results.pop(0) if self.results else None
        if result is not None:
            self.event.set()
        return result


class _StopAfterWait(threading.Event):
    def wait(self, timeout=None):
        assert timeout is not None
        self.set()
        return True


class _Sandbox:
    def __init__(self, events):
        self.events = events
        self.cleaned = []

    def cleanup_task_containers(self, task_id):
        self.events.append(("cleanup", task_id))
        self.cleaned.append(task_id)
        return 1


def _runtime(engine, worker):
    runtime = SandboxExecutionRuntime.__new__(SandboxExecutionRuntime)
    runtime.engine = engine
    runtime.worker = worker
    runtime.sandbox = _Sandbox(engine.events)
    return runtime


def test_worker_process_recovers_expired_leases_and_polls_until_stop():
    event = _StopAfterWait()
    engine = _Engine(recovered=2)
    worker = _Worker(event, [])
    run_worker(_runtime(engine, worker), stop_event=event, poll_interval=0.1)
    assert engine.recovery_calls == 1
    assert engine.unknown_outcome_task_types == ("sandbox.execution.v1",)
    assert worker.calls == 1
    assert engine.lock_acquired
    assert engine.lock_released


def test_worker_cleans_orphaned_container_before_recovering_expired_lease():
    event = _StopAfterWait()
    engine = _Engine(recovered=1)
    engine.expired_tasks = [{
        "payload": {"task": {"task_id": "expired-task-1"}},
    }]
    worker = _Worker(event, [])
    runtime = _runtime(engine, worker)
    run_worker(runtime, stop_event=event, poll_interval=0.1)
    assert runtime.sandbox.cleaned == ["expired-task-1"]
    assert engine.events.index(("cleanup", "expired-task-1")) < engine.events.index(
        ("recover", ("sandbox.execution.v1",))
    )
    assert engine.lock_released
    assert engine.lock_acquired


def test_worker_process_finishes_current_task_before_stopping():
    event = threading.Event()
    engine = _Engine()
    worker = _Worker(event, [{"state": "succeeded"}])
    run_worker(_runtime(engine, worker), stop_event=event, poll_interval=0.1)
    assert worker.calls == 1
    assert engine.recovery_calls == 1
    assert engine.lock_acquired
    assert engine.lock_released


def test_worker_poll_interval_rejects_invalid_values():
    for value in (True, False, 0, 31, "1", None):
        with unittest.TestCase().subTest(value=value):
            with unittest.TestCase().assertRaises(ValueError):
                _poll_interval({"sandbox_execution_poll_interval_seconds": value})

def test_worker_poll_interval_accepts_bounded_numeric_value():
    assert _poll_interval({"sandbox_execution_poll_interval_seconds": 2}) == 2.0
