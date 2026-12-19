"""Explicit lifecycle supervisor for paired-device inference workers.

No thread starts at import or construction time. A caller must explicitly start
the service and retain responsibility for stop()/join() during application
shutdown. The worker itself remains lease-fenced and performs at most one job
per cycle.
"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time
from typing import Callable

from automation.local_inference_worker import LocalInferenceWorker


@dataclass(frozen=True)
class RemoteWorkerHealth:
    status: str
    cycles: int
    completed_jobs: int
    failed_jobs: int
    consecutive_errors: int
    last_job_id: str | None
    last_error_code: str | None


class RemoteInferenceSupervisor:
    """Run an explicitly started, single-device worker with bounded backoff."""

    def __init__(
        self,
        worker: LocalInferenceWorker,
        *,
        idle_interval_seconds: float = 2.0,
        error_backoff_initial_seconds: float = 1.0,
        error_backoff_max_seconds: float = 30.0,
        max_consecutive_errors: int = 8,
        on_health: Callable[[RemoteWorkerHealth], object] | None = None,
        authorization_check: Callable[[], bool] | None = None,
    ) -> None:
        if not isinstance(worker, LocalInferenceWorker):
            raise TypeError("worker must be a LocalInferenceWorker")
        for name, value, low, high in (
            ("idle_interval_seconds", idle_interval_seconds, 0.1, 300.0),
            ("error_backoff_initial_seconds", error_backoff_initial_seconds, 0.1, 60.0),
            ("error_backoff_max_seconds", error_backoff_max_seconds, 0.1, 300.0),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise ValueError(name + "_out_of_range")
        if error_backoff_max_seconds < error_backoff_initial_seconds:
            raise ValueError("error_backoff_max_less_than_initial")
        if type(max_consecutive_errors) is not int or not 1 <= max_consecutive_errors <= 100:
            raise ValueError("max_consecutive_errors_out_of_range")
        if on_health is not None and not callable(on_health):
            raise TypeError("on_health_must_be_callable")
        if authorization_check is not None and not callable(authorization_check):
            raise TypeError("authorization_check_must_be_callable")

        self.worker = worker
        self.idle_interval_seconds = float(idle_interval_seconds)
        self.error_backoff_initial_seconds = float(error_backoff_initial_seconds)
        self.error_backoff_max_seconds = float(error_backoff_max_seconds)
        self.max_consecutive_errors = max_consecutive_errors
        self.on_health = on_health
        self.authorization_check = authorization_check
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._health = RemoteWorkerHealth("stopped", 0, 0, 0, 0, None, None)

    @property
    def health(self) -> RemoteWorkerHealth:
        with self._lock:
            return self._health

    @property
    def running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start one worker thread; repeated starts are rejected."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("remote_worker_already_running")
            if self._thread is not None and self._thread.is_alive() is False:
                self._thread = None
            self._stop.clear()
            self._health = RemoteWorkerHealth("starting", 0, 0, 0, 0, None, None)
            thread = threading.Thread(
                target=self._run,
                name="yuki-remote-inference-worker",
                daemon=False,
            )
            self._thread = thread
            thread.start()

    def stop(self, *, timeout: float | None = None) -> bool:
        """Request graceful stop and join; return False if a bounded provider call remains."""
        if timeout is not None and (
            isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or timeout < 0 or timeout > 3600
        ):
            raise ValueError("stop_timeout_out_of_range")
        self._stop.set()
        with self._lock:
            thread = self._thread
        if thread is None:
            return True
        if thread is threading.current_thread():
            raise RuntimeError("remote_worker_cannot_join_itself")
        thread.join(timeout)
        return not thread.is_alive()

    def _publish(self, health: RemoteWorkerHealth) -> None:
        with self._lock:
            self._health = health
        if self.on_health is not None:
            try:
                self.on_health(health)
            except Exception:
                # UI/telemetry callbacks must not change worker authorization or lifecycle.
                pass

    def _run(self) -> None:
        cycles = completed = failed = consecutive = 0
        last_job_id = last_error_code = None
        status = "running"
        backoff = self.error_backoff_initial_seconds
        self._publish(RemoteWorkerHealth(status, cycles, completed, failed, consecutive, None, None))
        try:
            while not self._stop.is_set():
                try:
                    authorized = True
                    if self.authorization_check is not None:
                        try:
                            authorized = self.authorization_check() is True
                        except Exception:
                            authorized = False
                    if not authorized:
                        status = "session_expired"
                        last_error_code = "desktop_session_not_authorized"
                        self._publish(RemoteWorkerHealth(status, cycles, completed, failed, consecutive, last_job_id, last_error_code))
                        return
                    result = self.worker.run_once()
                    cycles += 1
                    if result.claimed:
                        last_job_id = result.job_id
                        if result.status == "succeeded":
                            completed += 1
                        elif result.status == "failed":
                            failed += 1
                    consecutive = 0
                    last_error_code = None
                    backoff = self.error_backoff_initial_seconds
                    self._publish(RemoteWorkerHealth(
                        "running", cycles, completed, failed, consecutive,
                        last_job_id, last_error_code,
                    ))
                    delay = 0.0 if result.claimed else self.idle_interval_seconds
                except PermissionError:
                    # Device revocation/authentication failure is terminal; do not retry.
                    status = "revoked"
                    last_error_code = "device_authentication_failed"
                    self._publish(RemoteWorkerHealth(
                        status, cycles, completed, failed, consecutive,
                        last_job_id, last_error_code,
                    ))
                    return
                except Exception:
                    cycles += 1
                    consecutive += 1
                    last_error_code = "worker_cycle_failed"
                    if consecutive >= self.max_consecutive_errors:
                        status = "failed"
                        self._publish(RemoteWorkerHealth(
                            status, cycles, completed, failed, consecutive,
                            last_job_id, last_error_code,
                        ))
                        return
                    status = "degraded"
                    self._publish(RemoteWorkerHealth(
                        status, cycles, completed, failed, consecutive,
                        last_job_id, last_error_code,
                    ))
                    delay = backoff
                    backoff = min(self.error_backoff_max_seconds, backoff * 2)
                if delay and self._stop.wait(delay):
                    break
        finally:
            final_status = "stopped" if status in ("running", "degraded") else status
            self._publish(RemoteWorkerHealth(
                final_status, cycles, completed, failed, consecutive,
                last_job_id, last_error_code,
            ))
