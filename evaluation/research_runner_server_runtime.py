"""Explicit, supervised lifecycle for the opt-in research receipt listener.

The supervisor owns one already-bound server. It never installs process signal
handlers and never starts a listener as a side effect of construction/import.
"""
from __future__ import annotations

from threading import Event, RLock, Thread
from typing import Any


class ResearchRunnerServerSupervisor:
    """Start/stop a research receipt server with observable failure semantics."""

    def __init__(self, server: Any, *, startup_timeout_seconds: float = 5.0,
                 shutdown_timeout_seconds: float = 10.0) -> None:
        if not callable(getattr(server, "serve_forever", None)):
            raise TypeError("research_runner_server_required")
        if not callable(getattr(server, "shutdown", None)) or not callable(getattr(server, "server_close", None)):
            raise TypeError("research_runner_server_lifecycle_required")
        if not callable(getattr(server, "wait_until_serving", None)):
            raise TypeError("research_runner_server_readiness_contract_required")
        for value, name in ((startup_timeout_seconds, "startup"), (shutdown_timeout_seconds, "shutdown")):
            if type(value) not in (int, float) or isinstance(value, bool) or not 0.1 <= value <= 60:
                raise ValueError("research_runner_" + name + "_timeout_invalid")
        self._server = server
        self._startup_timeout = float(startup_timeout_seconds)
        self._shutdown_timeout = float(shutdown_timeout_seconds)
        self._lock = RLock()
        self._state = "created"
        self._thread: Thread | None = None
        self._failure: BaseException | None = None
        self._cancel_start = False
        self._entering_serve_loop = False
        self._closed = False

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def failure(self) -> BaseException | None:
        with self._lock:
            return self._failure

    def _serve(self) -> None:
        with self._lock:
            if self._cancel_start:
                self._state = "stopped"
                return
            self._entering_serve_loop = True
        try:
            self._server.serve_forever(poll_interval=0.25)
        except BaseException as exc:
            with self._lock:
                self._failure = exc
                self._state = "failed"
            self._close_listener()
        else:
            with self._lock:
                if self._state in {"running", "stopping"}:
                    self._state = "stopped"
            self._close_listener()

    def _close_listener(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._server.server_close()

    def start(self) -> None:
        with self._lock:
            if self._state == "running":
                return
            if self._state != "created":
                raise RuntimeError("research_runner_supervisor_not_restartable:" + self._state)
            self._state = "starting"
            self._thread = Thread(
                target=self._serve, name="yuki-research-runner-receipts", daemon=False,
            )
            thread = self._thread
            thread.start()
        try:
            ready = self._server.wait_until_serving(self._startup_timeout)
        except BaseException:
            self.stop()
            raise
        if not ready:
            failure = self.failure
            self.stop()
            if failure is not None:
                raise RuntimeError("research_runner_server_start_failed") from failure
            raise TimeoutError("research_runner_server_start_timeout")
        with self._lock:
            if self._state == "failed":
                failure = self._failure
                self._close_listener()
                raise RuntimeError("research_runner_server_start_failed") from failure
            if self._state != "starting":
                raise RuntimeError("research_runner_server_state_changed_during_start")
            self._state = "running"

    def stop(self) -> None:
        with self._lock:
            if self._state == "stopped" and self._closed:
                return
            thread = self._thread
            state = self._state
            if state == "created":
                self._state = "stopped"
            elif state in {"starting", "running"}:
                self._state = "stopping"
            entering = self._entering_serve_loop
            if state == "starting" and not entering:
                # Cancel before the serving thread crosses the serve_forever
                # boundary; never call shutdown() before its loop is active.
                self._cancel_start = True
        if thread is not None and thread.is_alive():
            if state == "running":
                self._server.shutdown()
            elif state == "starting" and entering:
                if not self._server.wait_until_serving(self._shutdown_timeout):
                    thread.join(self._shutdown_timeout)
                    if thread.is_alive():
                        raise TimeoutError("research_runner_server_start_abort_timeout")
                else:
                    self._server.shutdown()
            thread.join(self._shutdown_timeout)
            if thread.is_alive():
                raise TimeoutError("research_runner_server_shutdown_timeout")
        with self._lock:
            self._close_listener()
            if self._state != "failed":
                self._state = "stopped"

    def __enter__(self) -> "ResearchRunnerServerSupervisor":
        self.start()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.stop()
