"""Production composition boundary for activation-enforced specialist workers.

All security-sensitive stores and host process adapters are injected by the
deployment host. Constructing this object has no process or task side effects;
the caller must explicitly invoke start().
"""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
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


class WorkerFleetStartupError(RuntimeError):
    """Fleet startup failed; report workers remaining after cooperative cleanup."""

    def __init__(
        self, failed_worker_id: str, started_worker_ids: tuple[str, ...],
        stopped_worker_ids: tuple[str, ...], unresolved_worker_ids: tuple[str, ...],
    ):
        super().__init__("worker_fleet_start_failed:" + failed_worker_id)
        self.failed_worker_id = failed_worker_id
        self.started_worker_ids = started_worker_ids
        self.stopped_worker_ids = stopped_worker_ids
        self.unresolved_worker_ids = unresolved_worker_ids


@dataclass(frozen=True)
class SpecialistWorkerFleet:
    """Explicit lifecycle for a prevalidated collection of specialist deployments."""

    deployments: tuple[SpecialistWorkerDeployment, ...]
    _lifecycle_lock: RLock = field(default_factory=RLock, init=False, repr=False, compare=False)
    _owned_worker_ids: set[str] = field(default_factory=set, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.deployments) is not tuple:
            raise TypeError("worker_fleet_deployments_must_be_tuple")
        if not self.deployments:
            raise ValueError("worker_fleet_empty")
        if any(not isinstance(item, SpecialistWorkerDeployment) for item in self.deployments):
            raise TypeError("worker_fleet_deployment_invalid")
        worker_ids = [item.worker.worker_id for item in self.deployments]
        if len(set(worker_ids)) != len(worker_ids):
            raise ValueError("worker_fleet_duplicate_id")

    def validate(self) -> None:
        """Preflight all workers before starting any process."""
        for deployment in self.deployments:
            deployment.process_manager.validate_supervisor(deployment.supervisor)
            if deployment.worker is not deployment.supervisor.worker:
                raise ValueError("worker_fleet_identity_mismatch")
            if deployment.health().get("status") != "not_managed":
                raise ValueError("worker_fleet_member_already_managed")

    def health(self) -> tuple[dict, ...]:
        return tuple(item.health() for item in self.deployments)

    def start_all(self) -> tuple[dict, ...]:
        """Start in declaration order under one serialized fleet lifecycle."""
        with self._lifecycle_lock:
            self.validate()
            started: list[SpecialistWorkerDeployment] = []
            snapshots: list[dict] = []
            for deployment in self.deployments:
                try:
                    snapshots.append(deployment.start())
                    started.append(deployment)
                    # Record ownership immediately so an incomplete rollback
                    # remains retryable by this fleet after startup fails.
                    self._owned_worker_ids.add(deployment.worker.worker_id)
                except Exception as exc:
                    stopped: list[str] = []
                    unresolved: list[str] = []
                    # Only tear down workers started by this invocation.
                    # Another fleet controller may share the same deployment;
                    # a failed duplicate start must never stop its live process.
                    cleanup_candidates = list(started)
                    for active in reversed(cleanup_candidates):
                        worker_id = active.worker.worker_id
                        try:
                            result = active.stop()
                            if result.get("status") == "stopped":
                                stopped.append(worker_id)
                                self._owned_worker_ids.discard(worker_id)
                            else:
                                # Keep ownership of a live/stopping process;
                                # stop_all() can retry cooperative shutdown.
                                unresolved.append(worker_id)
                        except Exception:
                            unresolved.append(worker_id)
                    raise WorkerFleetStartupError(
                        deployment.worker.worker_id,
                        tuple(item.worker.worker_id for item in started),
                        tuple(stopped), tuple(unresolved),
                    ) from exc
            return tuple(snapshots)

    def stop_all(self) -> tuple[dict, ...]:
        """Stop only deployments this fleet successfully started."""
        with self._lifecycle_lock:
            results = []
            for deployment in reversed(self.deployments):
                worker_id = deployment.worker.worker_id
                if worker_id not in self._owned_worker_ids:
                    results.append({
                        "worker_id": worker_id,
                        "status": "not_owned", "graceful": True,
                    })
                    continue
                try:
                    result = deployment.stop()
                    results.append(result)
                    if result.get("status") == "stopped":
                        self._owned_worker_ids.discard(worker_id)
                except KeyError:
                    results.append({
                        "worker_id": worker_id,
                        "status": "not_managed", "graceful": True,
                    })
                    self._owned_worker_ids.discard(worker_id)
                except Exception:
                    results.append({
                        "worker_id": worker_id,
                        "status": "stop_failed", "graceful": False,
                    })
            return tuple(results)
