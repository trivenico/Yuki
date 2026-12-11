from __future__ import annotations

from threading import Event
import time

import pytest

from evaluation.research_runner_server_runtime import ResearchRunnerServerSupervisor


class _FakeServer:
    def __init__(self, *, fail=False, ready=True):
        self.entered = Event()
        self.release = Event()
        self.fail = fail
        self.ready = ready
        self.closed = 0
        self.shutdown_calls = 0

    def serve_forever(self, poll_interval=0.25):
        self.entered.set()
        if self.fail:
            raise OSError("listener failed")
        self.release.wait(2)

    def wait_until_serving(self, timeout):
        return self.entered.wait(timeout) and self.ready

    def shutdown(self):
        self.shutdown_calls += 1
        self.release.set()

    def server_close(self):
        self.closed += 1


def test_supervisor_does_not_start_until_explicit_start():
    server = _FakeServer()
    supervisor = ResearchRunnerServerSupervisor(server)
    assert supervisor.state == "created"
    assert not server.entered.is_set()
    supervisor.start()
    assert supervisor.state == "running"
    supervisor.stop()
    assert supervisor.state == "stopped"
    assert server.closed == 1


def test_supervisor_start_and_stop_are_idempotent_but_not_restartable():
    server = _FakeServer()
    supervisor = ResearchRunnerServerSupervisor(server)
    supervisor.start()
    supervisor.start()
    supervisor.stop()
    supervisor.stop()
    assert server.shutdown_calls == 1
    assert server.closed == 1
    with pytest.raises(RuntimeError, match="not_restartable"):
        supervisor.start()


def test_supervisor_surfaces_serve_loop_failure_and_closes_listener():
    server = _FakeServer(fail=True)
    supervisor = ResearchRunnerServerSupervisor(server)
    with pytest.raises(RuntimeError, match="start_failed"):
        supervisor.start()
    assert supervisor.state == "failed"
    assert isinstance(supervisor.failure, OSError)
    assert server.closed == 1


def test_supervisor_closes_listener_after_readiness_timeout():
    server = _FakeServer(ready=False)
    supervisor = ResearchRunnerServerSupervisor(server, startup_timeout_seconds=0.1)
    with pytest.raises(TimeoutError, match="start_timeout"):
        supervisor.start()
    assert supervisor.state == "stopped"
    assert server.closed == 1


def test_supervisor_rejects_unbounded_or_invalid_timeouts():
    with pytest.raises(ValueError, match="timeout_invalid"):
        ResearchRunnerServerSupervisor(_FakeServer(), startup_timeout_seconds=0)
