"""Conversation runtime shutdown dependency-order regression coverage."""
import threading

from api.runtime import ConversationRuntime


def _runtime_for_shutdown(application, scheduler):
    runtime = ConversationRuntime.__new__(ConversationRuntime)
    runtime._closed = False
    runtime._closing = False
    runtime._close_lock = threading.Lock()
    runtime._request_condition = threading.Condition()
    runtime._active_http_requests = 0
    runtime._request_drain_timeout_seconds = 0.1
    runtime._request_drain_error = None
    runtime.task_plan_recovery_service = None
    runtime.task_worker_deployment = None
    runtime.task_execution_runtime = None
    runtime._task_execution_closed = True
    runtime.incident_scheduler_deployment = scheduler
    runtime._incident_scheduler_stopped = False
    runtime._incident_scheduler_shutdown_error = None
    runtime._task_worker_shutdown_error = None
    runtime._startup_cleanup_error = None
    runtime._application_closed = False
    runtime.application = application
    return runtime


def test_application_resources_remain_open_when_incident_scheduler_stop_is_unconfirmed():
    events = []

    class Application:
        def close(self):
            events.append("application_close")

    class Scheduler:
        stopped = False

        def stop(self):
            events.append("scheduler_stop")

        def health(self):
            return {"status": "stopped" if self.stopped else "running"}

    scheduler = Scheduler()
    runtime = _runtime_for_shutdown(Application(), scheduler)

    runtime._close_locked()
    assert events == ["scheduler_stop"]
    assert runtime._incident_scheduler_shutdown_error == "incident_scheduler_shutdown_timeout"
    assert runtime._application_closed is False
    assert runtime._closed is False

    scheduler.stopped = True
    runtime._close_locked()
    assert events == ["scheduler_stop", "scheduler_stop", "application_close"]
    assert runtime._application_closed is True
    assert runtime._closed is True


def test_application_close_failure_remains_retryable_after_dependents_stop():
    events = []

    class Application:
        attempts = 0

        def close(self):
            self.attempts += 1
            events.append("application_close")
            if self.attempts == 1:
                raise RuntimeError("temporary close failure")

    class Scheduler:
        def stop(self):
            events.append("scheduler_stop")

        def health(self):
            return {"status": "stopped"}

    app = Application()
    runtime = _runtime_for_shutdown(app, Scheduler())

    try:
        runtime._close_locked()
    except RuntimeError as exc:
        assert str(exc) == "temporary close failure"
    else:
        raise AssertionError("application close failure must propagate")

    assert runtime._application_closed is False
    assert runtime._closed is False

    runtime._close_locked()
    assert events == [
        "scheduler_stop", "application_close",
        "scheduler_stop", "application_close",
    ]
    assert runtime._application_closed is True
    assert runtime._closed is True
