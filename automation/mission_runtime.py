"""Shared single-owner composition for Yuki mission and specialist services.

This factory wires one durable task journal and one owner authorization boundary.
It never starts workers. A worker is constructed only when a provider manager
and explicit role mapping are supplied, and remains disabled unless the host
injects an execution-permit callback.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping

from core.auth import SingleOwnerAuthService
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.delegation_loop import DelegationLoop
from automation.mission_materializer import MissionMaterializer
from automation.mission_proposals import MissionProposalStore
from automation.single_owner_mission_authorizer import SingleOwnerMissionAuthorizer
from automation.specialist_worker import SpecialistTaskWorker
from automation.specialist_worker_factory import build_registered_specialist_worker
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from automation.worker_supervisor import WorkerSupervisor
from automation.worker_health_store import WorkerHealthEventStore


@dataclass(frozen=True)
class SingleOwnerMissionRuntime:
    """Services sharing one owner identity and one durable task runtime."""

    authorizer: SingleOwnerMissionAuthorizer
    workflow_store: WorkflowRunStore
    task_runtime: TaskRuntime
    coordinator: SpecialistAgentCoordinator
    proposals: MissionProposalStore
    materializer: MissionMaterializer
    worker: SpecialistTaskWorker | None
    delegation_loop: DelegationLoop | None
    worker_supervisor: WorkerSupervisor | None
    worker_event_store: WorkerHealthEventStore | None = None

    def shutdown(self, timeout: float = 10.0) -> bool:
        """Signal the worker to stop and wait boundedly for active handlers."""
        if self.worker is None:
            return True
        store = self.worker_event_store
        owner_id = self.authorizer.owner_id
        worker_id = self.worker.worker_id
        if store is not None:
            try:
                store.append(owner_id=owner_id, worker_id=worker_id, kind="worker_stopping",
                             actor_id=owner_id)
            except Exception:
                # Telemetry failure must never prevent a safe shutdown signal.
                pass
        stopped = self.worker.shutdown(timeout)
        if store is not None:
            try:
                if stopped:
                    store.append(owner_id=owner_id, worker_id=worker_id, kind="worker_stopped",
                                 actor_id=owner_id)
                else:
                    store.append(owner_id=owner_id, worker_id=worker_id,
                                 kind="worker_shutdown_timeout", actor_id=owner_id,
                                 metadata={"active_handler_count": self.worker.health_snapshot().active_handler_count})
            except Exception:
                # The shutdown result describes worker state, not journal health.
                pass
        return stopped

    def __post_init__(self) -> None:
        """Reject partially wired or cross-runtime service graphs."""
        if self.worker_event_store is not None and not isinstance(self.worker_event_store, WorkerHealthEventStore):
            raise TypeError("worker_event_store must be a WorkerHealthEventStore or None")
        if not isinstance(self.authorizer, SingleOwnerMissionAuthorizer):
            raise TypeError("authorizer must be a SingleOwnerMissionAuthorizer")
        if not isinstance(self.workflow_store, WorkflowRunStore):
            raise TypeError("workflow_store must be a WorkflowRunStore")
        if not isinstance(self.task_runtime, TaskRuntime) or self.task_runtime.store is not self.workflow_store:
            raise ValueError("task_runtime must share the composed workflow_store")
        if not isinstance(self.coordinator, SpecialistAgentCoordinator) or self.coordinator.runtime is not self.task_runtime:
            raise ValueError("coordinator must share the composed task_runtime")
        if not isinstance(self.proposals, MissionProposalStore):
            raise TypeError("proposals must be a MissionProposalStore")
        if not isinstance(self.materializer, MissionMaterializer):
            raise TypeError("materializer must be a MissionMaterializer")
        if self.materializer.proposals is not self.proposals or self.materializer.coordinator is not self.coordinator:
            raise ValueError("materializer must share the composed proposal store and coordinator")
        if self.worker is None:
            if self.delegation_loop is not None or self.worker_supervisor is not None:
                raise ValueError("delegation_loop and worker_supervisor require a configured worker")
        else:
            if not isinstance(self.worker, SpecialistTaskWorker):
                raise TypeError("worker must be a SpecialistTaskWorker or None")
            if not isinstance(self.delegation_loop, DelegationLoop):
                raise TypeError("a configured worker requires a DelegationLoop")
            if not isinstance(self.worker_supervisor, WorkerSupervisor):
                raise TypeError("a configured worker requires a WorkerSupervisor")
            if self.worker_supervisor.runtime is not self.task_runtime or self.worker_supervisor.worker is not self.worker:
                raise ValueError("worker_supervisor must share the composed worker and task runtime")
            if self.delegation_loop.coordinator is not self.coordinator or self.delegation_loop.worker is not self.worker:
                raise ValueError("delegation_loop must share the composed coordinator and worker")


def build_single_owner_mission_runtime(
    *,
    auth_service: SingleOwnerAuthService,
    database_path: str,
    agents: Iterable[SpecialistAgent],
    provider_manager=None,
    agent_roles: Mapping[str, str] | None = None,
    provider_preferences: Mapping[str, tuple[str, ...]] | None = None,
    allow_cloud: bool = False,
    execution_permit: Callable[[], bool] | None = None,
) -> SingleOwnerMissionRuntime:
    """Compose mission services without enabling background execution.

    Owner identity is resolved once from the single-owner auth service. API
    handlers must still derive request actors from their authenticated session.
    The optional execution permit is a host policy, not a model/API argument.
    """
    if not isinstance(auth_service, SingleOwnerAuthService):
        raise TypeError("auth_service must be a SingleOwnerAuthService")
    if not isinstance(database_path, str) or not database_path.strip():
        raise ValueError("database_path must be non-empty text")
    if not callable(execution_permit) and execution_permit is not None:
        raise TypeError("execution_permit must be callable or None")
    if type(allow_cloud) is not bool:
        raise TypeError("allow_cloud must be a boolean")
    selected_agents = tuple(agents)
    if not selected_agents:
        raise ValueError("at least one reviewed specialist agent is required")
    if (provider_manager is None) != (agent_roles is None):
        raise ValueError("provider_manager and agent_roles must be supplied together")

    path = str(Path(database_path).expanduser())
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    authorizer = SingleOwnerMissionAuthorizer(auth_service)
    workflow_store = WorkflowRunStore(path)
    worker_event_store = WorkerHealthEventStore(path)
    task_runtime = TaskRuntime(
        workflow_store,
        authorize=authorizer.authorize_task_runtime,
    )
    coordinator = SpecialistAgentCoordinator(
        task_runtime,
        path,
        selected_agents,
        authorize=authorizer.authorize,
    )
    proposals = MissionProposalStore(
        path,
        authorize=authorizer.authorize,
    )
    materializer = MissionMaterializer(
        proposals,
        coordinator,
        authorize=authorizer.authorize,
    )

    worker = None
    delegation_loop = None
    worker_supervisor = None
    if provider_manager is not None:
        worker = build_registered_specialist_worker(
            coordinator=coordinator,
            runtime=task_runtime,
            actor_id=authorizer.owner_id,
            worker_id="yuki-specialist-worker",
            service_actor_id=authorizer.WORKER_PRINCIPAL_ID,
            provider_manager=provider_manager,
            agent_roles=agent_roles,
            provider_preferences=provider_preferences,
            allow_cloud=allow_cloud,
            claim_allowed=execution_permit,
        )
        delegation_loop = DelegationLoop(coordinator, worker)

        def record_lease_heartbeat_loss(event_worker_id: str) -> None:
            # Keep the event deliberately content-free: no task ID, provider
            # exception, prompt, argument, or result enters the lifecycle journal.
            worker_event_store.append(
                owner_id=authorizer.owner_id,
                worker_id=event_worker_id,
                kind="lease_heartbeat_lost",
                actor_id=authorizer.WORKER_PRINCIPAL_ID,
                metadata={"error_code": "lease_lost"},
            )

        worker.on_lease_heartbeat_lost = record_lease_heartbeat_loss
        worker_event_store.append(
            owner_id=authorizer.owner_id, worker_id=worker.worker_id,
            kind="worker_configured", actor_id=authorizer.owner_id,
            metadata={"status": "disabled" if execution_permit is None else "permit_configured"},
        )
        worker_supervisor = WorkerSupervisor(
            task_runtime,
            worker,
            recovery_actor_id=authorizer.SUPERVISOR_PRINCIPAL_ID,
            execution_permit=execution_permit,
            event_store=worker_event_store,
            owner_id=authorizer.owner_id,
        )

    return SingleOwnerMissionRuntime(
        authorizer=authorizer,
        workflow_store=workflow_store,
        task_runtime=task_runtime,
        coordinator=coordinator,
        proposals=proposals,
        materializer=materializer,
        worker=worker,
        delegation_loop=delegation_loop,
        worker_supervisor=worker_supervisor,
        worker_event_store=worker_event_store,
    )
