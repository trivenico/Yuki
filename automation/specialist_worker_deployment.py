"""Explicit host composition for activation-enforced specialist workers.

Construction is side-effect free: no process is started and no task is claimed.
The host must inject a genuine isolated-process adapter before start() can run.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping

from automation.agent_activation import AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime
from automation.worker_process_manager import WorkerProcessManager
from automation.worker_supervisor import WorkerSupervisor


@dataclass(frozen=True)
class SpecialistWorkerDeployment:
    """A composed but not automatically started specialist deployment."""

    worker: SpecialistTaskWorker
    supervisor: WorkerSupervisor
    process_manager: WorkerProcessManager

    def start(self) -> dict:
        return self.process_manager.start(
            worker_id=self.worker.worker_id,
            supervisor=self.supervisor,
        )

    def stop(self) -> dict:
        return self.process_manager.request_stop(worker_id=self.worker.worker_id)

    def health(self) -> dict:
        """Report process liveness only, not readiness or task success."""
        return self.process_manager.snapshot(worker_id=self.worker.worker_id)


def build_specialist_worker_deployment(
    *,
    runtime: TaskRuntime,
    worker_id: str,
    service_actor_id: str,
    handlers: Mapping[str, Callable[[str], str]],
    activation_registry: AgentActivationRegistry,
    agent_health_store: AgentHealthStore,
    process_adapter,
    lease_seconds: int = 60,
    max_tasks_per_cycle: int = 10,
    recovery_limit: int = 50,
    max_workers: int = 1,
    join_timeout_seconds: float = 10.0,
    readiness_timeout_seconds: float = 15.0,
    readiness_poll_seconds: float = 0.05,
) -> SpecialistWorkerDeployment:
    """Compose one worker against shared, host-owned authorization dependencies.

    Handler callables are trusted host code. Manifests never supply executable
    code, imports, process arguments, environment variables, or file paths.
    Every configured specialist must currently resolve through the exact
    activation registry. The worker checks activation again before invocation.
    """
    if not isinstance(runtime, TaskRuntime):
        raise TypeError("runtime_invalid")
    if not isinstance(activation_registry, AgentActivationRegistry):
        raise TypeError("activation_registry_invalid")
    if not isinstance(agent_health_store, AgentHealthStore):
        raise TypeError("agent_health_store_invalid")
    if not isinstance(handlers, Mapping) or not handlers:
        raise ValueError("handlers_required")
    for agent_id in handlers:
        if activation_registry.resolve(agent_id=agent_id) is None:
            raise ValueError("agent_not_activatable:" + str(agent_id))

    worker = SpecialistTaskWorker(
        runtime,
        worker_id=worker_id,
        service_actor_id=service_actor_id,
        handlers=handlers,
        lease_seconds=lease_seconds,
        activation_registry=activation_registry,
    )
    supervisor = WorkerSupervisor(
        runtime,
        worker,
        max_tasks_per_cycle=max_tasks_per_cycle,
        recovery_limit=recovery_limit,
        max_workers=max_workers,
        agent_health_store=agent_health_store,
    )
    manager = WorkerProcessManager(
        activation_registry,
        process_adapter,
        join_timeout_seconds=join_timeout_seconds,
        readiness_timeout_seconds=readiness_timeout_seconds,
        readiness_poll_seconds=readiness_poll_seconds,
    )
    return SpecialistWorkerDeployment(worker, supervisor, manager)
