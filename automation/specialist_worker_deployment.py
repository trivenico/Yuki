"""Production composition boundary for activation-enforced specialist workers.

All security-sensitive stores and host process adapters are injected by the
deployment host. Constructing this object has no process or task side effects;
the caller must explicitly invoke start().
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
    """Fully wired, but not yet started, specialist worker deployment."""

    worker: SpecialistTaskWorker
    supervisor: WorkerSupervisor
    process_manager: WorkerProcessManager

    def start(self) -> dict:
        """Explicitly start the configured worker through its host adapter."""
        return self.process_manager.start(
            worker_id=self.worker.worker_id, supervisor=self.supervisor,
        )

    def stop(self) -> dict:
        """Request cooperative shutdown; never force-kill an in-flight handler."""
        return self.process_manager.request_stop(worker_id=self.worker.worker_id)

    def health(self) -> dict:
        """Return process-manager liveness only, not task or provider readiness."""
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
    workload_credential_provider: Callable[[str, str, str], str],
    lease_seconds: int = 60,
    heartbeat_interval_seconds: float | None = None,
    max_tasks_per_cycle: int = 10,
    recovery_limit: int = 50,
    max_workers: int = 1,
    join_timeout_seconds: float = 10.0,
) -> SpecialistWorkerDeployment:
    """Compose a worker using one shared activation and health authority.

    Handler functions are trusted host code. Manifest data never supplies
    executable code, process arguments, environment variables, or file paths.
    Every configured agent must be active and resolve against the exact
    activation registry before composition succeeds; the worker checks again
    immediately before each task handler invocation.

    The process adapter must create an isolated host process and invoke the
    supplied target with target(stop_event=stop_event). The stop event must be
    shareable with that process. No default adapter is provided: production
    deployments must supply and test their own OS-specific implementation.
    """
    if not isinstance(runtime, TaskRuntime):
        raise TypeError("runtime_invalid")
    if runtime.authorization_gateway is None or runtime.policy_revision is None:
        raise ValueError("production_worker_requires_central_authorization")
    if (runtime.workload_credential_verifier is None or not runtime.workload_audience
            or runtime.delegation_authority is None or not runtime.require_workload_delegation):
        raise ValueError("production_worker_requires_authenticated_delegated_workload_identity")
    if not callable(workload_credential_provider):
        raise TypeError("workload_credential_provider_invalid")
    if not isinstance(activation_registry, AgentActivationRegistry):
        raise TypeError("activation_registry_invalid")
    if not isinstance(agent_health_store, AgentHealthStore):
        raise TypeError("agent_health_store_invalid")
    if not isinstance(handlers, Mapping) or not handlers:
        raise ValueError("handlers_required")
    if any(not isinstance(agent_id, str) or not callable(handler)
           for agent_id, handler in handlers.items()):
        raise ValueError("handlers_invalid")
    for agent_id in handlers:
        if activation_registry.resolve(agent_id=agent_id) is None:
            raise ValueError("agent_not_activatable:" + str(agent_id))

    worker = SpecialistTaskWorker(
        runtime, worker_id=worker_id, service_actor_id=service_actor_id,
        handlers=handlers, lease_seconds=lease_seconds,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        workload_credential_provider=workload_credential_provider,
        activation_registry=activation_registry,
    )
    supervisor = WorkerSupervisor(
        runtime, worker, max_tasks_per_cycle=max_tasks_per_cycle,
        recovery_limit=recovery_limit, max_workers=max_workers,
        agent_health_store=agent_health_store,
    )
    process_manager = WorkerProcessManager(
        activation_registry, process_adapter,
        join_timeout_seconds=join_timeout_seconds,
    )
    return SpecialistWorkerDeployment(
        worker=worker, supervisor=supervisor, process_manager=process_manager,
    )
