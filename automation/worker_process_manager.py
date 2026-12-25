"""Host-injected process lifecycle for activation-enforced specialist workers.

The manager deliberately does not choose an executable, build a shell command,
or provide an OS process implementation. A deployment host must inject a
trusted adapter that creates a genuinely isolated process and a process-shared
cooperative stop event. No automatic restart or uncertain-task replay occurs.
"""
from __future__ import annotations

import re
from threading import RLock

from automation.agent_activation import AgentActivationRegistry
from automation.worker_supervisor import WorkerSupervisor

_WORKER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


class WorkerProcessManager:
    """Manage explicitly started worker processes through a trusted adapter.

    Adapter contract:
      * create_stop_event() returns an object with set().
      * start(target, *, stop_event, worker_id) returns a process handle.
      * The handle exposes is_alive() and join(timeout).
      * start() must return only after process creation has been attempted.
      * The adapter invokes target(stop_event=stop_event) in the child process.

    The adapter owns process isolation, environment construction, resource
    limits, signal semantics, and secret delivery. Test fakes are not isolation.
    """

    def __init__(
        self,
        activation_registry: AgentActivationRegistry,
        process_adapter,
        *,
        join_timeout_seconds: float = 10.0,
    ) -> None:
        if not isinstance(activation_registry, AgentActivationRegistry):
            raise TypeError("activation_registry_invalid")
        if not callable(getattr(process_adapter, "create_stop_event", None)) or not callable(
            getattr(process_adapter, "start", None)
        ):
            raise TypeError("process_adapter_invalid")
        if (
            isinstance(join_timeout_seconds, bool)
            or not isinstance(join_timeout_seconds, (int, float))
            or not 0.1 <= join_timeout_seconds <= 300
        ):
            raise ValueError("join_timeout_seconds_out_of_range")
        self.activation_registry = activation_registry
        self.process_adapter = process_adapter
        self.join_timeout_seconds = float(join_timeout_seconds)
        self._handles: dict[str, tuple[object, object]] = {}
        self._lock = RLock()

    def _validate_supervisor(self, supervisor: WorkerSupervisor) -> None:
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
        self._validate_supervisor(supervisor)
        if supervisor.worker.worker_id != worker_id:
            raise ValueError("worker_id_mismatch")
        with self._lock:
            if worker_id in self._handles:
                raise ValueError("worker_already_managed")
            stop_event = self.process_adapter.create_stop_event()
            if not callable(getattr(stop_event, "set", None)):
                raise TypeError("process_stop_event_invalid")
            handle = self.process_adapter.start(
                supervisor.run_forever,
                stop_event=stop_event,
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
                try:
                    handle.join(0)
                except Exception:
                    pass
                raise RuntimeError("worker_process_failed_to_start")
            self._handles[worker_id] = (handle, stop_event)
            return self.snapshot(worker_id=worker_id)

    def request_stop(self, *, worker_id: str) -> dict:
        if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
            raise ValueError("worker_id_invalid")
        with self._lock:
            managed = self._handles.get(worker_id)
            if managed is None:
                raise KeyError("worker_not_managed")
            handle, stop_event = managed
            stop_event.set()
            handle.join(self.join_timeout_seconds)
            alive = bool(handle.is_alive())
            if not alive:
                del self._handles[worker_id]
            return {
                "worker_id": worker_id,
                "status": "stopping" if alive else "stopped",
                "graceful": not alive,
            }

    def snapshot(self, *, worker_id: str | None = None) -> dict | tuple[dict, ...]:
        with self._lock:
            if worker_id is not None:
                if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
                    raise ValueError("worker_id_invalid")
                managed = self._handles.get(worker_id)
                if managed is None:
                    return {"worker_id": worker_id, "status": "not_managed"}
                handle, _stop_event = managed
                return {
                    "worker_id": worker_id,
                    "status": "running" if handle.is_alive() else "exited",
                }
            return tuple(
                {
                    "worker_id": key,
                    "status": "running" if handle.is_alive() else "exited",
                }
                for key, (handle, _stop_event) in sorted(self._handles.items())
            )

    def prune_exited(self) -> tuple[str, ...]:
        """Forget exited handles only; never restart or replay their work."""
        with self._lock:
            exited = tuple(
                worker_id
                for worker_id, (handle, _event) in self._handles.items()
                if not handle.is_alive()
            )
            for worker_id in exited:
                del self._handles[worker_id]
            return exited
