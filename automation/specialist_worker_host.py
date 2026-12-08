"""Explicit production composition for the specialist worker service.

This module is the deployment boundary between durable application state,
reserved worker authorization, approved agent handlers, and POSIX processes.
Construction is side-effect-free with respect to task execution and processes;
the host must call start() explicitly from its single-threaded main process.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

from automation.agent_activation import AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.capability_catalog import CAPABILITIES
from automation.specialist_worker_deployment import (
    SpecialistWorkerFleet,
    build_specialist_worker_deployment,
)
from automation.task_runtime import TaskRuntime
from automation.worker_host_bootstrap import (
    start_posix_worker_fleet,
    stop_worker_fleet,
)
from automation.worker_service_principal import (
    WorkerServicePrincipal,
    build_worker_task_runtime,
)
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService


@dataclass(frozen=True)
class SpecialistWorkerSpec:
    """Trusted host configuration for one worker; never populated from a request."""

    worker_id: str
    agent_ids: tuple[str, ...]
    process_adapter: object
    lease_seconds: int = 60
    heartbeat_interval_seconds: float | None = None
    max_tasks_per_cycle: int = 10
    recovery_limit: int = 50
    max_workers: int = 1
    join_timeout_seconds: float = 10.0


@dataclass(frozen=True)
class SpecialistWorkerHost:
    """A fully validated worker fleet with explicit process lifecycle methods."""

    runtime: TaskRuntime
    service_principal: WorkerServicePrincipal
    coordinator: SpecialistAgentCoordinator
    fleet: SpecialistWorkerFleet

    def start(self) -> tuple[dict, ...]:
        """Start only through the guarded POSIX single-threaded bootstrap."""
        return start_posix_worker_fleet(self.fleet)

    def stop(self) -> tuple[dict, ...]:
        """Cooperatively stop the fleet; unresolved processes remain observable."""
        return stop_worker_fleet(self.fleet)

    def health(self) -> tuple[dict, ...]:
        return self.fleet.health()


def compose_specialist_worker_host(
    *,
    workflow_store: WorkflowRunStore,
    auth_service: BuiltInAuthService,
    service_principal: WorkerServicePrincipal,
    user_authorize: Callable[[str, str, str], bool],
    activation_registry: AgentActivationRegistry,
    agent_health_store: AgentHealthStore,
    worker_specs: Sequence[SpecialistWorkerSpec],
    coordinator_factory: Callable[[TaskRuntime], SpecialistAgentCoordinator],
    registry_actor_id: str,
) -> SpecialistWorkerHost:
    """Compose one shared task runtime and a preflighted fleet from trusted inputs.

    The workflow store is injected, never reopened. Each worker receives only
    handlers resolved from the current approved activation registry. No service
    account, session, task, process, thread, or API-server lifecycle is created.
    """
    if not isinstance(workflow_store, WorkflowRunStore):
        raise TypeError("workflow_store_invalid")
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service_invalid")
    if not isinstance(service_principal, WorkerServicePrincipal):
        raise TypeError("service_principal_invalid")
    if not callable(user_authorize):
        raise TypeError("user_authorize_invalid")
    if not callable(coordinator_factory):
        raise TypeError("coordinator_factory_invalid")
    if (not isinstance(registry_actor_id, str) or not registry_actor_id.strip()
            or registry_actor_id != registry_actor_id.strip() or len(registry_actor_id) > 200):
        raise ValueError("registry_actor_id_invalid")
    if not isinstance(activation_registry, AgentActivationRegistry):
        raise TypeError("activation_registry_invalid")
    if not isinstance(agent_health_store, AgentHealthStore):
        raise TypeError("agent_health_store_invalid")
    if (not isinstance(worker_specs, Sequence)
            or isinstance(worker_specs, (str, bytes))
            or not 1 <= len(worker_specs) <= 32):
        raise ValueError("worker_specs_out_of_range")

    runtime = build_worker_task_runtime(
        store=workflow_store,
        service_principal=service_principal,
        auth_service=auth_service,
        user_authorize=user_authorize,
    )

    coordinator = coordinator_factory(runtime)
    if (not isinstance(coordinator, SpecialistAgentCoordinator)
            or coordinator.runtime is not runtime):
        raise ValueError("coordinator_runtime_mismatch")
    registered_agents = {
        item["agent_id"]: item
        for item in coordinator.list_agents(actor_id=registry_actor_id)
    }
    supported_capabilities = frozenset(item.capability_id for item in CAPABILITIES)

    deployments = []
    seen_workers: set[str] = set()
    for spec in worker_specs:
        if not isinstance(spec, SpecialistWorkerSpec):
            raise TypeError("worker_spec_invalid")
        if (not isinstance(spec.worker_id, str) or not spec.worker_id.strip()
                or spec.worker_id != spec.worker_id.strip()
                or len(spec.worker_id) > 200 or "\x00" in spec.worker_id):
            raise ValueError("worker_id_invalid")
        if spec.worker_id in seen_workers:
            raise ValueError("worker_id_duplicate")
        seen_workers.add(spec.worker_id)
        if (not isinstance(spec.agent_ids, tuple) or not 1 <= len(spec.agent_ids) <= 32
                or any(not isinstance(agent_id, str) or not agent_id for agent_id in spec.agent_ids)
                or len(set(spec.agent_ids)) != len(spec.agent_ids)):
            raise ValueError("worker_agent_ids_invalid")

        handlers = {}
        for agent_id in spec.agent_ids:
            registered = registered_agents.get(agent_id)
            if (registered is None or registered.get("enabled") is not True
                    or registered.get("action") != "emit"
                    or not (supported_capabilities & set(registered.get("capabilities", ())))):
                raise ValueError("worker_agent_not_registered_or_enabled:" + agent_id)
            binding = activation_registry.resolve(agent_id=agent_id)
            if (binding is None or not callable(binding.handler)
                    or not set(registered.get("capabilities", ())) <= set(binding.capabilities)):
                raise ValueError("agent_not_activatable:" + str(agent_id))
            handlers[agent_id] = binding.handler

        deployments.append(build_specialist_worker_deployment(
            runtime=runtime,
            worker_id=spec.worker_id,
            service_actor_id=service_principal.actor_id,
            handlers=handlers,
            activation_registry=activation_registry,
            agent_health_store=agent_health_store,
            process_adapter=spec.process_adapter,
            lease_seconds=spec.lease_seconds,
            heartbeat_interval_seconds=spec.heartbeat_interval_seconds,
            max_tasks_per_cycle=spec.max_tasks_per_cycle,
            recovery_limit=spec.recovery_limit,
            max_workers=spec.max_workers,
            join_timeout_seconds=spec.join_timeout_seconds,
        ))

    fleet = SpecialistWorkerFleet(tuple(deployments))
    # Whole-fleet validation occurs during composition, before a caller can
    # accidentally start only a partially valid deployment.
    fleet.validate()
    return SpecialistWorkerHost(
        runtime=runtime,
        service_principal=service_principal,
        coordinator=coordinator,
        fleet=fleet,
    )
