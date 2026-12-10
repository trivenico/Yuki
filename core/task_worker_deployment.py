"""Explicitly supervised polling deployment for the durable Brain task worker.

Importing or composing this deployment starts no threads. The host starts it
from ASGI lifespan startup and stops it during graceful shutdown.
"""
from __future__ import annotations

import threading
import weakref
from datetime import datetime, timezone
from typing import Any

from core.task_execution_runtime import TaskExecutionRuntime


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskWorkerDeployment:
    """Poll one TaskExecutionRuntime with bounded idle/error backoff."""

    def __init__(
        self,
        runtime: TaskExecutionRuntime,
        *,
        poll_interval: float = 0.5,
        max_error_backoff: float = 30.0,
        shutdown_timeout: float = 30.0,
    ) -> None:
        if not isinstance(runtime, TaskExecutionRuntime):
            raise TypeError("runtime must be a TaskExecutionRuntime")
        for name, value, minimum, maximum in (
            ("poll_interval", poll_interval, 0.01, 60.0),
            ("max_error_backoff", max_error_backoff, 0.01, 300.0),
            ("shutdown_timeout", shutdown_timeout, 0.1, 300.0),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"{name} must be a finite number")
            if not minimum <= float(value) <= maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}")
        self.runtime = runtime
        with runtime._deployment_lock:
            existing = (
                runtime._worker_deployment_ref()
                if runtime._worker_deployment_ref is not None else None
            )
            if existing is not None:
                raise ValueError("task_execution_runtime_already_has_worker_deployment")
            runtime._worker_deployment_ref = weakref.ref(self)
        self.poll_interval = float(poll_interval)
        self.max_error_backoff = float(max_error_backoff)
        self.shutdown_timeout = float(shutdown_timeout)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = "stopped"
        self._processed = 0
        self._idle_polls = 0
        self._consecutive_errors = 0
        self._total_errors = 0
        self._last_error = None
        self._last_poll_at = None
        self._last_result_status = None

    def start(self, *, ready_timeout: float = 5.0) -> None:
        """Start one daemon worker thread and wait for its loop to become ready."""
        if isinstance(ready_timeout, bool) or not isinstance(ready_timeout, (int, float)) or not 0.1 <= ready_timeout <= 30:
            raise ValueError("ready_timeout must be between 0.1 and 30 seconds")
        with self._lock:
            if self._state == "running":
                if self._thread is not None and self._thread.is_alive():
                    return
                self._state = "failed"
                self._last_error = "worker_thread_exited"
                raise RuntimeError("task_worker_thread_exited_requires_process_restart")
            if self._state in {"starting", "stopping"}:
                raise RuntimeError("task_worker_transition_in_progress")
            if self._state == "failed":
                raise RuntimeError("task_worker_failed_requires_process_restart")
            if self.runtime.health["status"] != "ready":
                raise RuntimeError("task_execution_runtime_not_ready")
            self._stop.clear()
            self._ready.clear()
            self._state = "starting"
            self._thread = threading.Thread(
                target=self._run, name="yuki-brain-task-worker", daemon=True,
            )
            try:
                self._thread.start()
            except Exception:
                self._state = "failed"
                self._last_error = "thread_start_failed"
                raise
        if not self._ready.wait(float(ready_timeout)):
            self.stop(timeout=min(self.shutdown_timeout, 5.0))
            raise RuntimeError("task_worker_readiness_timeout")
        with self._lock:
            if self._state != "running":
                raise RuntimeError("task_worker_failed_during_startup")

    def _run(self) -> None:
        with self._lock:
            if self._stop.is_set():
                self._state = "stopped"
            else:
                self._state = "running"
            self._ready.set()
        while not self._stop.is_set():
            try:
                result = self.runtime.run_once()
                with self._lock:
                    self._consecutive_errors = 0
                    self._last_error = None
                    self._last_poll_at = _utc_now()
                    if result is None:
                        self._idle_polls += 1
                        delay = self.poll_interval
                    else:
                        self._processed += 1
                        self._last_result_status = (
                            result.get("status") if isinstance(result, dict) else "completed"
                        )
                        delay = 0.0
            except Exception as exc:
                with self._lock:
                    self._consecutive_errors += 1
                    self._total_errors += 1
                    self._last_error = type(exc).__name__[:80]
                    exponent = min(self._consecutive_errors - 1, 10)
                    delay = min(
                        self.max_error_backoff,
                        self.poll_interval * (2 ** exponent),
                    )
            if delay <= 0:
                # Yield without introducing a timer or delaying queue draining.
                self._stop.wait(0)
            else:
                self._stop.wait(delay)
        with self._lock:
            self._state = "stopped"
            self._ready.set()

    def stop(self, *, timeout: float | None = None) -> bool:
        """Request cooperative shutdown and wait at most the configured bound."""
        wait_for = self.shutdown_timeout if timeout is None else timeout
        if isinstance(wait_for, bool) or not isinstance(wait_for, (int, float)) or not 0 <= wait_for <= 300:
            raise ValueError("timeout must be between 0 and 300 seconds")
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                self._state = "stopped"
                return True
            self._state = "stopping"
            self._stop.set()
        if thread is not threading.current_thread():
            thread.join(float(wait_for))
        stopped = not thread.is_alive()
        with self._lock:
            if stopped:
                self._state = "stopped"
        return stopped

    @property
    def health(self) -> dict[str, Any]:
        """Return counters and lifecycle state, never task IDs or exception text."""
        with self._lock:
            thread_alive = bool(self._thread and self._thread.is_alive())
            state = self._state
            return {
                "status": (
                    "ready" if state == "running" and thread_alive
                    else "degraded" if state == "failed" or (state == "running" and not thread_alive)
                    else state
                ),
                "state": state,
                "thread_alive": thread_alive,
                "processed_tasks": self._processed,
                "idle_polls": self._idle_polls,
                "total_errors": self._total_errors,
                "consecutive_errors": self._consecutive_errors,
                "last_error_type": self._last_error,
                "last_poll_at": self._last_poll_at,
                "last_result_status": self._last_result_status,
                "poll_interval_seconds": self.poll_interval,
                "max_error_backoff_seconds": self.max_error_backoff,
            }
