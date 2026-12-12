"""Explicitly supervised background lifecycle for signed task-event archiving.

Construction is inert. The host must call start() after provisioning the signer,
independent verifier, immutable archive adapter, and TaskStore. Shutdown requests
stop between batches; an in-flight archive call is allowed to finish.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import threading
from typing import Callable

from core.task_event_checkpoint_archive import TaskEventCheckpointArchiver


@dataclass(frozen=True)
class TaskEventArchiveWorkerHealth:
    status: str
    cycles: int
    processed: int
    archived: int
    failed: int
    consecutive_errors: int
    last_cycle_at: str | None
    last_error_code: str | None
    thread_alive: bool


class TaskEventArchiveWorker:
    """Own one explicit thread that drains the signed task-event archive outbox."""

    def __init__(
        self, archiver: TaskEventCheckpointArchiver, *,
        batch_size: int = 50, idle_interval_seconds: float = 2.0,
        error_backoff_initial_seconds: float = 1.0,
        error_backoff_max_seconds: float = 60.0,
        max_consecutive_errors: int = 8,
        on_health: Callable[[TaskEventArchiveWorkerHealth], object] | None = None,
    ) -> None:
        if not isinstance(archiver, TaskEventCheckpointArchiver):
            raise TypeError("task_event_archive_worker_archiver_invalid")
        if type(batch_size) is not int or not 1 <= batch_size <= 500:
            raise ValueError("task_event_archive_worker_batch_size_invalid")
        for name, value, low, high in (
            ("idle_interval_seconds", idle_interval_seconds, 0.05, 300.0),
            ("error_backoff_initial_seconds", error_backoff_initial_seconds, 0.05, 60.0),
            ("error_backoff_max_seconds", error_backoff_max_seconds, 0.05, 600.0),
        ):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not low <= value <= high):
                raise ValueError(name + "_invalid")
        if error_backoff_max_seconds < error_backoff_initial_seconds:
            raise ValueError("task_event_archive_worker_backoff_range_invalid")
        if type(max_consecutive_errors) is not int or not 1 <= max_consecutive_errors <= 100:
            raise ValueError("task_event_archive_worker_error_limit_invalid")
        if on_health is not None and not callable(on_health):
            raise TypeError("task_event_archive_worker_health_callback_invalid")
        self.archiver = archiver
        self.batch_size = batch_size
        self.idle_interval_seconds = float(idle_interval_seconds)
        self.error_backoff_initial_seconds = float(error_backoff_initial_seconds)
        self.error_backoff_max_seconds = float(error_backoff_max_seconds)
        self.max_consecutive_errors = max_consecutive_errors
        self.on_health = on_health
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._cycle_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status = "idle"
        self._cycles = self._processed = self._archived = self._failed = 0
        self._consecutive_errors = 0
        self._last_cycle_at = self._last_error_code = None

    def status(self) -> dict:
        """Expose the minimal worker contract consumed by composition shutdown."""
        health = self.health()
        return {"thread_alive": health.thread_alive, "status": health.status}

    def health(self) -> TaskEventArchiveWorkerHealth:
        with self._lock:
            thread = self._thread
            return TaskEventArchiveWorkerHealth(
                status=self._status, cycles=self._cycles, processed=self._processed,
                archived=self._archived, failed=self._failed,
                consecutive_errors=self._consecutive_errors,
                last_cycle_at=self._last_cycle_at,
                last_error_code=self._last_error_code,
                thread_alive=bool(thread and thread.is_alive()),
            )

    def _publish(self) -> None:
        callback = self.on_health
        if callback is not None:
            try:
                callback(self.health())
            except Exception:
                # Observability callbacks must not stop durable archive processing.
                pass

    def run_once(self, *, now: datetime | None = None) -> dict:
        """Run one bounded archive batch; safe to call from a deployment job."""
        # Serialize scheduled and externally triggered drains through one gate.
        with self._cycle_lock:
            result = self.archiver.archive_pending(limit=self.batch_size, now=now)
            if not isinstance(result, dict) or any(
                type(result.get(key)) is not int or result[key] < 0
                for key in ("processed", "archived", "failed")
            ):
                raise ValueError("task_event_archive_worker_result_invalid")
            if result["archived"] + result["failed"] > result["processed"]:
                raise ValueError("task_event_archive_worker_result_inconsistent")
            with self._lock:
                self._cycles += 1
                self._processed += result["processed"]
                self._archived += result["archived"]
                self._failed += result["failed"]
                self._consecutive_errors = 0
                self._last_error_code = None
                self._last_cycle_at = datetime.now(timezone.utc).isoformat()
        self._publish()
        return result

    def start(self) -> None:
        """Start exactly one managed worker thread; repeated starts are rejected."""
        with self._lock:
            if self._thread is not None:
                raise RuntimeError("task_event_archive_worker_already_started")
            self._stop.clear()
            self._status = "starting"
            self._thread = threading.Thread(
                target=self._run, name="yuki-task-event-archive", daemon=False,
            )
            self._thread.start()

    def _run(self) -> None:
        with self._lock:
            self._status = "running"
        self._publish()
        terminal_failure = False
        while not self._stop.is_set():
            try:
                result = self.run_once()
                if result["processed"] == 0:
                    self._stop.wait(self.idle_interval_seconds)
            except Exception as exc:
                with self._lock:
                    self._consecutive_errors += 1
                    self._last_error_code = (
                        "authorization_denied" if isinstance(exc, PermissionError)
                        else "archive_cycle_failed"
                    )
                    self._status = "degraded"
                    consecutive = self._consecutive_errors
                self._publish()
                if isinstance(exc, PermissionError) or consecutive >= self.max_consecutive_errors:
                    terminal_failure = True
                    break
                delay = min(
                    self.error_backoff_max_seconds,
                    self.error_backoff_initial_seconds * (2 ** (consecutive - 1)),
                )
                self._stop.wait(delay)
        with self._lock:
            self._status = "failed" if terminal_failure else "stopped"
        self._publish()

    def stop(self, *, timeout_seconds: float = 30.0) -> bool:
        """Request graceful stop and join; False means an in-flight adapter is still active."""
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                or not math.isfinite(timeout_seconds) or not 0 <= timeout_seconds <= 600):
            raise ValueError("task_event_archive_worker_stop_timeout_invalid")
        with self._lock:
            thread = self._thread
            if thread is None:
                if self._status not in {"failed", "stopped"}:
                    self._status = "stopped"
                return True
            self._stop.set()
        if thread is threading.current_thread():
            return False
        thread.join(float(timeout_seconds))
        stopped = not thread.is_alive()
        if not stopped:
            with self._lock:
                self._status = "stopping"
        return stopped


__all__ = ["TaskEventArchiveWorker", "TaskEventArchiveWorkerHealth"]
