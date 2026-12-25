"""Host-injected process lifecycle for activation-enforced specialist workers.

The manager deliberately does not choose an executable, build a shell command,
or provide an OS process implementation. A deployment host must inject a
trusted adapter that creates a genuinely isolated process and a process-shared
cooperative stop event. No automatic restart or uncertain-task replay occurs.
"""
from __future__ import annotations

import math
import re
from threading import RLock
from time import monotonic

from automation.agent_activation import AgentActivationRegistry
from automation.worker_supervisor import WorkerSupervisor

_WORKER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


class WorkerProcessManager:
    """Manage explicitly started worker processes through a trusted adapter.

    Adapter contract:
      * create_stop_event() returns an object with set(), is_set(), wait().
      * create_ready_event() returns an object with set() and wait(timeout).
      * start(target, *, stop_event, ready_event, worker_id) returns a process handle.
      * The handle exposes is_alive() and join(timeout).
      * start() must return only after process creation has been attempted.
      * The adapter invokes the supplied zero-argument target in the child process.

    The adapter owns process isolation, environment construction, resource
    limits, signal semantics, and secret delivery. Test fakes are not isolation.
    """

    def __init__(
        self,
        activation_registry: AgentActivationRegistry,
        process_adapter,
        *,
        join_timeout_seconds: float = 10.0,
        readiness_timeout_seconds: float = 15.0,
        readiness_poll_seconds: float = 0.05,
    ) -> None:
        if not isinstance(activation_registry, AgentActivationRegistry):
            raise TypeError("activation_registry_invalid")
        if (not callable(getattr(process_adapter, "create_stop_event", None))
                or not callable(getattr(process_adapter, "create_ready_event", None))
                or not callable(getattr(process_adapter, "start", None))):
            raise TypeError("process_adapter_invalid")
        for name, value, low, high in (
            ("join_timeout_seconds", join_timeout_seconds, 0.1, 300.0),
            ("readiness_timeout_seconds", readiness_timeout_seconds, 0.1, 300.0),
            ("readiness_poll_seconds", readiness_poll_seconds, 0.01, 1.0),
        ):
            try:
                finite = math.isfinite(value)
            except (OverflowError, TypeError, ValueError):
                finite = False
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not finite or not low <= value <= high):
                raise ValueError(name + "_out_of_range")
        self.activation_registry = activation_registry
        self.process_adapter = process_adapter
        self.join_timeout_seconds = float(join_timeout_seconds)
        self.readiness_timeout_seconds = float(readiness_timeout_seconds)
        self.readiness_poll_seconds = float(readiness_poll_seconds)
        self._handles: dict[str, tuple[object, object]] = {}
        self._starting: set[str] = set()
        self._startup_failed: set[str] = set()
        self._lock = RLock()

    def validate_supervisor(self, supervisor: WorkerSupervisor) -> None:
        if not isinstance(supervisor, WorkerSupervisor):
            raise TypeError("worker_supervisor_invalid")
        worker = supervisor.worker
        if worker.activation_registry is not self.activation_registry:
            raise ValueError("worker_activation_registry_mismatch")
        if not worker.handlers:
            raise ValueError("worker_handlers_empty")
        for agent_id in worker.handlers:
            if self.activation_registry.resolve(agent_id=agent_id) is None:
                raise ValueError("worker_agent_not_activatable:" + agent_id)

    def start(self, *, worker_id: str, supervisor: WorkerSupervisor) -> dict:
        if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise ValueError("worker_id_invalid")
        self.validate_supervisor(supervisor)
        if supervisor.worker.worker_id != worker_id:
            raise ValueError("worker_id_mismatch")

        # Reserve the identity under the lock, but never hold the manager-wide
        # lock while waiting for process startup/readiness. Other workers and
        # health snapshots must remain responsive during a slow bootstrap.
        with self._lock:
            if worker_id in self._handles or worker_id in self._starting:
                raise ValueError("worker_already_managed")
            self._starting.add(worker_id)

        handle = None
        stop_event = None
        try:
            stop_event = self.process_adapter.create_stop_event()
            ready_event = self.process_adapter.create_ready_event()
            if (not callable(getattr(stop_event, "set", None))
                    or not callable(getattr(stop_event, "is_set", None))
                    or not callable(getattr(stop_event, "wait", None))):
                raise TypeError("process_stop_event_invalid")
            if (not callable(getattr(ready_event, "set", None))
                    or not callable(getattr(ready_event, "wait", None))):
                raise TypeError("process_ready_event_invalid")

            # Event construction is host-supplied code and may take time or
            # trigger external state changes. Recheck activation immediately
            # before handing execution to the process adapter.
            self.validate_supervisor(supervisor)

            def run_worker():
                def on_health(health):
                    if health.status == "running":
                        ready_event.set()
                return supervisor.run_forever(stop_event=stop_event, on_health=on_health)

            handle = self.process_adapter.start(
                run_worker, stop_event=stop_event, ready_event=ready_event,
                worker_id=worker_id,
            )
            if not callable(getattr(handle, "is_alive", None)) or not callable(
                getattr(handle, "join", None)
            ):
                stop_event.set()
                join = getattr(handle, "join", None)
                if callable(join):
                    join(self.join_timeout_seconds)
                raise TypeError("process_handle_invalid")

            with self._lock:
                self._handles[worker_id] = (handle, stop_event)

            try:
                process_started = bool(handle.is_alive())
            except Exception:
                stop_event.set()
                try:
                    handle.join(self.join_timeout_seconds)
                except Exception:
                    pass
                raise RuntimeError("worker_process_start_check_failed") from None
            if not process_started:
                handle.join(0)
                raise RuntimeError("worker_process_failed_to_start")

            deadline = monotonic() + self.readiness_timeout_seconds
            while True:
                remaining = deadline - monotonic()
                if ready_event.wait(min(self.readiness_poll_seconds, max(0.0, remaining))):
                    if not handle.is_alive():
                        handle.join(0)
                        raise RuntimeError("worker_process_exited_during_startup")
                    with self._lock:
                        self._starting.discard(worker_id)
                        self._startup_failed.discard(worker_id)
                    # snapshot() calls the host-supplied is_alive() method.
                    # Do not invoke it while the outer manager lock is held.
                    return self.snapshot(worker_id=worker_id)
                if not handle.is_alive():
                    handle.join(0)
                    raise RuntimeError("worker_process_exited_before_ready")
                if monotonic() >= deadline:
                    stop_event.set()
                    handle.join(self.join_timeout_seconds)
                    alive = bool(handle.is_alive())
                    with self._lock:
                        self._starting.discard(worker_id)
                        if alive:
                            self._startup_failed.add(worker_id)
                        else:
                            self._handles.pop(worker_id, None)
                    raise TimeoutError("worker_readiness_timeout")
        except Exception:
            # Keep a handle only when a child may still be alive: operators
            # must retain the ability to retry cooperative shutdown.
            with self._lock:
                self._starting.discard(worker_id)
            if handle is not None and stop_event is not None:
                try:
                    alive = bool(handle.is_alive())
                except Exception:
                    alive = True
                if alive:
                    try:
                        stop_event.set()
                        handle.join(self.join_timeout_seconds)
                        alive = bool(handle.is_alive())
                    except Exception:
                        alive = True
                with self._lock:
                    if alive:
                        self._handles[worker_id] = (handle, stop_event)
                        self._startup_failed.add(worker_id)
                    else:
                        self._handles.pop(worker_id, None)
                        self._startup_failed.discard(worker_id)
            raise

    def request_stop(self, *, worker_id: str) -> dict:
        if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise ValueError("worker_id_invalid")
        with self._lock:
            if worker_id in self._starting:
                raise RuntimeError("worker_start_in_progress")
            managed = self._handles.get(worker_id)
            if managed is None:
                raise KeyError("worker_not_managed")
            handle, stop_event = managed

        # Stop-event implementations are host supplied and may perform IPC.
        # Never call them while holding the manager-wide lock.
        stop_event.set()

        # A join may wait for the full shutdown grace period. Keep the
        # manager-wide lock free so unrelated workers and health snapshots
        # remain responsive while this worker exits.
        handle.join(self.join_timeout_seconds)
        try:
            alive = bool(handle.is_alive())
        except Exception:
            # A failed post-join probe is an unknown state, not confirmation
            # of exit. Keep the managed handle so shutdown can be retried.
            return {
                "worker_id": worker_id,
                "status": "health_check_failed",
                "graceful": False,
            }
        with self._lock:
            if self._handles.get(worker_id) is managed and not alive:
                del self._handles[worker_id]
                self._startup_failed.discard(worker_id)
        return {
            "worker_id": worker_id,
            "status": "stopping" if alive else "stopped",
            "graceful": not alive,
        }
    def snapshot(self, *, worker_id: str | None = None) -> dict | tuple[dict, ...]:
        # Copy manager-owned state under the lock, then query process handles
        # outside it. Process adapters are host supplied and is_alive() may
        # block or perform IPC; health reads must not serialize all workers.
        with self._lock:
            if worker_id is not None:
                if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
                    raise ValueError("worker_id_invalid")
                if worker_id in self._starting:
                    return {"worker_id": worker_id, "status": "starting"}
                managed = self._handles.get(worker_id)
                if managed is None:
                    return {"worker_id": worker_id, "status": "not_managed"}
                failed = worker_id in self._startup_failed
            else:
                starting = tuple(sorted(self._starting))
                managed_items = tuple(
                    (key, value, key in self._startup_failed)
                    for key, value in sorted(self._handles.items())
                    if key not in self._starting
                )

        if worker_id is not None:
            handle, _stop_event = managed
            try:
                alive = bool(handle.is_alive())
            except Exception:
                # A failed host probe is not proof that the child exited.
                # Preserve the handle and report uncertainty rather than
                # silently presenting a dead process or dropping supervision.
                return {"worker_id": worker_id, "status": "health_check_failed"}
            return {
                "worker_id": worker_id,
                "status": "starting_failed_stopping" if failed else "running" if alive else "exited",
            }

        snapshots = [
            {"worker_id": key, "status": "starting"}
            for key in starting
        ]
        for key, (handle, _stop_event), failed in managed_items:
            try:
                alive = bool(handle.is_alive())
            except Exception:
                snapshots.append({"worker_id": key, "status": "health_check_failed"})
                continue
            snapshots.append({
                "worker_id": key,
                "status": "starting_failed_stopping" if failed else "running" if alive else "exited",
            })
        return tuple(snapshots)

    def prune_exited(self) -> tuple[str, ...]:
        """Forget exited handles only; never restart or replay their work."""
        with self._lock:
            candidates = tuple(
                (worker_id, managed)
                for worker_id, managed in self._handles.items()
                if worker_id not in self._starting
            )

        # Do not execute host adapter code while holding the manager lock.
        exited_items = []
        for worker_id, managed in candidates:
            try:
                alive = bool(managed[0].is_alive())
            except Exception:
                # An unavailable health probe must never be interpreted as
                # process exit; retain the handle for a later reconciliation.
                continue
            if not alive:
                exited_items.append((worker_id, managed))
        exited = tuple(exited_items)
        removed = []
        with self._lock:
            for worker_id, managed in exited:
                # A concurrent stop/start may have replaced this handle.
                if (worker_id not in self._starting
                        and self._handles.get(worker_id) is managed):
                    del self._handles[worker_id]
                    self._startup_failed.discard(worker_id)
                    removed.append(worker_id)
        return tuple(removed)
