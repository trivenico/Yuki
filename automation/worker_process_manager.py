"""Host-injected process adapter for activation-enforced specialist workers.

No shell command, executable path, or implicit process implementation is used.
The deployment host supplies a process adapter (for example, a carefully
configured multiprocessing wrapper) and owns OS-level isolation and signals.
This manager never restarts a process or replays an uncertain task.
"""
from __future__ import annotations

import re
from threading import RLock

from automation.agent_activation import AgentActivationRegistry
from automation.worker_supervisor import WorkerSupervisor

_WORKER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


class WorkerProcessManager:
    """Start/stop explicitly configured workers through a trusted host adapter.

    Adapter contract:
      - create_stop_event() -> object with set()
      - start(target, *, stop_event, worker_id) -> handle
      - handle must expose is_alive() and join(timeout)
    The adapter is responsible for actually starting an isolated process and
    ensuring its stop event is process-shareable. It must not run an untrusted
    manifest-provided command or executable.
    """

    def __init__(
        self, activation_registry: AgentActivationRegistry, process_adapter,
        *, join_timeout_seconds: float = 10.0,
    ):
        if not isinstance(activation_registry, AgentActivationRegistry):
            raise TypeError("activation_registry_invalid")
        if not callable(getattr(process_adapter, "create_stop_event", None)) or not callable(
            getattr(process_adapter, "start", None)
        ):
            raise TypeError("process_adapter_invalid")
        if (isinstance(join_timeout_seconds, bool)
                or not isinstance(join_timeout_seconds, (int, float))
                or not 0.1 <= join_timeout_seconds <= 300):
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
        # Fail closed before process creation if any configured specialist is
        # not currently approved, activated, and backed by a trusted host binding.
        for agent_id in worker.handlers:
            if self.activation_registry.resolve(agent_id=agent_id) is None:
                raise ValueError("worker_agent_not_activatable:" + agent_id)

    def validate_supervisor(self, supervisor: WorkerSupervisor) -> None:
        """Public, side-effect-free preflight used by fleet composition."""
        self._validate_supervisor(supervisor)

    def start(self, *, worker_id: str, supervisor: WorkerSupervisor):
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
            target = supervisor.run_forever
            handle = self.process_adapter.start(
                target, stop_event=stop_event, worker_id=worker_id,
            )
            if not callable(getattr(handle, "is_alive", None)) or not callable(
                getattr(handle, "join", None)
            ):
                # If an adapter violated its contract after starting a process,
                # request cooperative shutdown before surfacing the error.
                stop_event.set()
                join = getattr(handle, "join", None)
                if callable(join):
                    join(self.join_timeout_seconds)
                raise TypeError("process_handle_invalid")
            # A real process adapter must return only after the OS has created
            # the process. If it is already dead, fail startup rather than
            # reporting a healthy deployment that never began running.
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
            self._handles[worker_id] = (handle, stop_event)
            return self.snapshot(worker_id=worker_id)

    def request_stop(self, *, worker_id: str) -> dict:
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

    @staticmethod
    def _process_status(handle: object) -> str:
        """Return unknown when the host adapter cannot establish liveness."""
        try:
            return "running" if bool(handle.is_alive()) else "exited"
        except Exception:
            # Observability must remain available during adapter failures. An
            # unknown process is never treated as exited or safe to forget.
            return "unknown"

    def snapshot(self, *, worker_id: str | None = None) -> dict | tuple[dict, ...]:
        with self._lock:
            items = (
                [(worker_id, self._handles[worker_id])]
                if worker_id is not None and worker_id in self._handles
                else ([] if worker_id is not None else sorted(self._handles.items()))
            )
            result = tuple({
                "worker_id": key,
                "status": self._process_status(handle),
            } for key, (handle, _stop_event) in items)
            return result[0] if worker_id is not None and result else (
                {"worker_id": worker_id, "status": "not_managed"}
                if worker_id is not None else result
            )

    def prune_exited(self) -> tuple[str, ...]:
        """Forget exited handles only; never relaunch them or touch task state."""
        with self._lock:
            exited = tuple(
                worker_id for worker_id, (handle, _event) in self._handles.items()
                if self._process_status(handle) == "exited"
            )
            for worker_id in exited:
                del self._handles[worker_id]
            return exited
