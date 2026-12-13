"""Host-injected process adapter for activation-enforced specialist workers.

The adapter owns OS isolation and supplies process-shareable stop/readiness
events. This manager verifies process creation and supervisor initialization;
it never restarts a process or replays an uncertain task.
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
    """Start/stop workers through a trusted host adapter.

    Adapter contract:
      - create_stop_event() -> process-shareable set(), is_set(), wait()
      - create_ready_event() -> process-shareable set(), wait(timeout)
      - start(target, *, stop_event, ready_event, worker_id) -> process handle
      - handle exposes is_alive() and join(timeout)

    Readiness is published only after WorkerSupervisor.run_forever initializes
    and reports its running state. Process creation alone is not readiness.
    """

    def __init__(
        self, activation_registry: AgentActivationRegistry, process_adapter,
        *, join_timeout_seconds: float = 10.0, readiness_timeout_seconds: float = 15.0,
        readiness_poll_seconds: float = 0.05,
    ):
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
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not low <= value <= high):
                raise ValueError(name + "_out_of_range")
        self.activation_registry = activation_registry
        self.process_adapter = process_adapter
        self.join_timeout_seconds = float(join_timeout_seconds)
        self.readiness_timeout_seconds = float(readiness_timeout_seconds)
        self.readiness_poll_seconds = float(readiness_poll_seconds)
        self._handles: dict[str, tuple[object, object]] = {}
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

    @staticmethod
    def _alive(handle) -> bool:
        try:
            return bool(handle.is_alive())
        except Exception:
            raise RuntimeError("worker_process_liveness_check_failed") from None

    def start(self, *, worker_id: str, supervisor: WorkerSupervisor):
        if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise ValueError("worker_id_invalid")
        self.validate_supervisor(supervisor)
        if supervisor.worker.worker_id != worker_id:
            raise ValueError("worker_id_mismatch")
        with self._lock:
            if worker_id in self._handles:
                raise ValueError("worker_already_managed")
            stop_event = self.process_adapter.create_stop_event()
            ready_event = self.process_adapter.create_ready_event()
            if (not callable(getattr(stop_event, "set", None))
                    or not callable(getattr(stop_event, "is_set", None))
                    or not callable(getattr(stop_event, "wait", None))):
                raise TypeError("process_stop_event_invalid")
            if (not callable(getattr(ready_event, "set", None))
                    or not callable(getattr(ready_event, "wait", None))):
                raise TypeError("process_ready_event_invalid")

            def run_worker():
                def on_health(health):
                    if health.status == "running":
                        ready_event.set()
                return supervisor.run_forever(stop_event=stop_event, on_health=on_health)

            handle = self.process_adapter.start(
                run_worker, stop_event=stop_event,
                ready_event=ready_event, worker_id=worker_id,
            )
            if not callable(getattr(handle, "is_alive", None)) or not callable(
                getattr(handle, "join", None)
            ):
                stop_event.set()
                join = getattr(handle, "join", None)
                if callable(join):
                    try:
                        join(self.join_timeout_seconds)
                    except Exception:
                        pass
                raise TypeError("process_handle_invalid")
            try:
                process_started = self._alive(handle)
            except RuntimeError:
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
                remaining = max(0.0, deadline - monotonic())
                try:
                    ready = bool(ready_event.wait(min(
                        self.readiness_poll_seconds, remaining,
                    )))
                    alive = self._alive(handle)
                except Exception:
                    stop_event.set()
                    try:
                        handle.join(self.join_timeout_seconds)
                    except Exception:
                        pass
                    raise RuntimeError("worker_process_readiness_check_failed") from None
                if ready:
                    if not alive:
                        handle.join(0)
                        raise RuntimeError("worker_process_exited_during_startup")
                    self._handles[worker_id] = (handle, stop_event)
                    return self.snapshot(worker_id=worker_id)
                if not alive:
                    handle.join(0)
                    raise RuntimeError("worker_process_exited_before_ready")
                if monotonic() >= deadline:
                    stop_event.set()
                    handle.join(self.join_timeout_seconds)
                    if self._alive(handle):
                        self._handles[worker_id] = (handle, stop_event)
                        self._startup_failed.add(worker_id)
                    raise TimeoutError("worker_readiness_timeout")

    def request_stop(self, *, worker_id: str) -> dict:
        with self._lock:
            managed = self._handles.get(worker_id)
            if managed is None:
                raise KeyError("worker_not_managed")
            handle, stop_event = managed
            stop_event.set()
            handle.join(self.join_timeout_seconds)
            alive = self._alive(handle)
            if not alive:
                del self._handles[worker_id]
                self._startup_failed.discard(worker_id)
            return {
                "worker_id": worker_id,
                "status": "stopping" if alive else "stopped",
                "graceful": not alive,
            }

    def snapshot(self, *, worker_id: str | None = None) -> dict | tuple[dict, ...]:
        with self._lock:
            items = (
                [(worker_id, self._handles[worker_id])]
                if worker_id is not None and worker_id in self._handles
                else ([] if worker_id is not None else sorted(self._handles.items()))
            )
            snapshots = []
            for key, (handle, _stop_event) in items:
                alive = self._alive(handle)
                status = (
                    "starting_failed_stopping" if alive and key in self._startup_failed
                    else "running" if alive else "exited"
                )
                snapshots.append({"worker_id": key, "status": status})
            result = tuple(snapshots)
            return result[0] if worker_id is not None and result else (
                {"worker_id": worker_id, "status": "not_managed"}
                if worker_id is not None else result
            )

    def prune_exited(self) -> tuple[str, ...]:
        """Forget exited handles only; never relaunch them or touch task state."""
        with self._lock:
            exited = tuple(
                worker_id for worker_id, (handle, _event) in self._handles.items()
                if not self._alive(handle)
            )
            for worker_id in exited:
                del self._handles[worker_id]
                self._startup_failed.discard(worker_id)
            return exited
