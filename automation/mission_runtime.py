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

    return SingleOwnerMissionRuntime(
        authorizer=authorizer,
        workflow_store=workflow_store,
        task_runtime=task_runtime,
        coordinator=coordinator,
        proposals=proposals,
        materializer=materializer,
        worker=worker,
        delegation_loop=delegation_loop,
    )
