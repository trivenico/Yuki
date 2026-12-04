"""Tenant-aware concurrent supervisor for owned specialist workers.

Each worker runs in its own host-owned thread while retaining its immutable
tenant/principal binding. The supervisor never performs task recovery or grants
tool permissions; those remain in the tenant runtime and trusted host factory.
"""
from __future__ import annotations

from threading import Event, Lock, Thread
from time import monotonic
from typing import Iterable

from automation.tenant_specialist_worker import TenantSpecialistTaskWorker


class TenantSpecialistWorkerSupervisor:
    """Run a bounded set of tenant-bound workers concurrently."""

    def __init__(
        self,
        workers: Iterable[TenantSpecialistTaskWorker],
        *,
        idle_sleep_seconds: float = 0.25,
    ) -> None:
        items = tuple(workers)
        if not 1 <= len(items) <= 64:
            raise ValueError("supervisor requires between 1 and 64 tenant workers.")
        if any(type(item) is not TenantSpecialistTaskWorker for item in items):
            raise TypeError("all workers must be TenantSpecialistTaskWorker instances.")
        worker_ids = [item.worker_id for item in items]
        if len(worker_ids) != len(set(worker_ids)):
            raise ValueError("tenant worker IDs must be unique within a supervisor.")
        if (
            isinstance(idle_sleep_seconds, bool)
            or not isinstance(idle_sleep_seconds, (int, float))
            or not 0.01 <= idle_sleep_seconds <= 30
        ):
            raise ValueError("idle_sleep_seconds must be between 0.01 and 30 seconds.")
        self.workers = items
        self.idle_sleep_seconds = float(idle_sleep_seconds)
        self._shutdown = Event()
        self._lock = Lock()
        self._running = False
        self._closed = False
        self._threads: dict[str, Thread] = {}
        self._cycles = {worker.worker_id: 0 for worker in items}
        self._claimed = {worker.worker_id: 0 for worker in items}
        self._idle_cycles = {worker.worker_id: 0 for worker in items}
        self._worker_errors = {worker.worker_id: 0 for worker in items}
        self._last_error_type: dict[str, str | None] = {
            worker.worker_id: None for worker in items
        }
        self._last_activity_at: dict[str, float | None] = {
            worker.worker_id: None for worker in items
        }

    def request_shutdown(self) -> None:
        """Stop new claims; in-flight synchronous handlers are allowed to unwind."""
        self._shutdown.set()

    def _worker_loop(self, worker: TenantSpecialistTaskWorker) -> None:
        worker_id = worker.worker_id
        while not self._shutdown.is_set():
            try:
                result = worker.run_once()
            except Exception as exc:
                with self._lock:
                    self._worker_errors[worker_id] += 1
                    self._last_error_type[worker_id] = type(exc).__name__
                # Back off only this worker; unrelated tenant workers continue.
                self._shutdown.wait(self.idle_sleep_seconds)
                continue
            with self._lock:
                self._cycles[worker_id] += 1
                if result is None:
                    self._idle_cycles[worker_id] += 1
                else:
                    self._claimed[worker_id] += 1
                    self._last_activity_at[worker_id] = monotonic()
                    self._last_error_type[worker_id] = None
            if result is None:
                self._shutdown.wait(self.idle_sleep_seconds)

    def run_until_shutdown(self) -> None:
        """Start one isolated thread per worker and join all after shutdown.

        This is deliberately not a timed/best-effort join: returning while a
        worker can still renew or mutate a task would make shutdown ambiguous.
        A stuck handler therefore keeps service shutdown pending and observable
        rather than allowing the host to claim the process stopped.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("tenant worker supervisor is closed.")
            if self._running:
                raise RuntimeError("tenant worker supervisor is already running.")
            self._running = True
            self._threads = {
                worker.worker_id: Thread(
                    target=self._worker_loop,
                    args=(worker,),
                    name=f"yuki-tenant-worker-{worker.worker_id[:32]}",
                    daemon=True,
                )
                for worker in self.workers
            }
            threads = tuple(self._threads.values())
        started_threads: list[Thread] = []
        try:
            for thread in threads:
                thread.start()
                started_threads.append(thread)
            self._shutdown.wait()
        except BaseException:
            # If startup fails part-way through, stop already-started workers
            # before joining them. Never leave an orphan poller running.
            self.request_shutdown()
            raise
        finally:
            for thread in started_threads:
                thread.join()
            with self._lock:
                self._running = False

    def close(self) -> None:
        """Request shutdown and mark closed only after every worker has joined."""
        self.request_shutdown()
        with self._lock:
            if self._running:
                raise RuntimeError("tenant worker shutdown is pending; run loop has not joined.")
            if any(thread.is_alive() for thread in self._threads.values()):
                raise RuntimeError("tenant worker shutdown is pending; worker thread remains active.")
            self._closed = True

    def health_snapshot(self) -> dict[str, object]:
        with self._lock:
            workers = []
            for worker in self.workers:
                worker_id = worker.worker_id
                thread = self._threads.get(worker_id)
                workers.append({
                    "worker_id": worker_id,
                    "tenant_id": worker.owner.tenant_id,
                    "owner_principal_id": worker.owner.owner_principal_id,
                    "thread_alive": bool(thread and thread.is_alive()),
                    "cycle_count": self._cycles[worker_id],
                    "claimed_task_count": self._claimed[worker_id],
                    "idle_cycle_count": self._idle_cycles[worker_id],
                    "worker_error_count": self._worker_errors[worker_id],
                    "last_error_type": self._last_error_type[worker_id],
                    "last_activity_monotonic": self._last_activity_at[worker_id],
                })
            running = self._running
            closed = self._closed
            shutdown_requested = self._shutdown.is_set()
        active = sum(1 for item in workers if item["thread_alive"])
        total_errors = sum(int(item["worker_error_count"]) for item in workers)
        state = (
            "closed" if closed else
            "shutdown_pending" if shutdown_requested and active else
            "shutdown_requested" if shutdown_requested else
            "running" if running else "not_started"
        )
        health = (
            "degraded" if total_errors else
            "shutting_down" if shutdown_requested and active else
            "stopped" if closed else
            "healthy" if running and active == len(workers) else
            "not_started"
        )
        return {
            "lifecycle_state": state,
            "health_state": health,
            "running": running,
            "closed": closed,
            "shutdown_requested": shutdown_requested,
            "worker_count": len(workers),
            "active_worker_count": active,
            "cycle_count": sum(int(item["cycle_count"]) for item in workers),
            "claimed_task_count": sum(int(item["claimed_task_count"]) for item in workers),
            "idle_cycle_count": sum(int(item["idle_cycle_count"]) for item in workers),
            "worker_error_count": total_errors,
            "last_error_type": next(
                (item["last_error_type"] for item in workers if item["last_error_type"]),
                None,
            ),
            "workers": tuple(workers),
            "recovery": "disabled; tenant-scoped recovery must be host-composed",
        }
