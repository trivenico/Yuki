"""Explicit authenticated desktop worker composition over the shared task runtime.

Construction is side-effect bounded: it creates no thread or scheduler. The
controller exposes only a user-triggered serial worker cycle after checking the
same live desktop session that owns the task records.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from automation.agent_activation import AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from automation.hosted_specialist_runtime import HostedSpecialistRuntime
from automation.specialist_catalog import build_specialist_agents, build_specialist_handlers
from automation.specialist_worker import SpecialistTaskWorker, build_provider_specialist_handlers
from automation.task_runtime import TaskRuntime
from automation.worker_supervisor import WorkerSupervisor

DESKTOP_WORKER_ACTOR = "yuki-desktop-worker-service"
_WORKER_ACTIONS = frozenset({
    "task:complete", "task:fail", "task:recover", "task:lease:renew",
})


@dataclass(frozen=True)
class DesktopWorkerRuntime:
    supervisor: WorkerSupervisor
    hosted_specialists: HostedSpecialistRuntime


def authorize_desktop_task_action(
    actor_id: str,
    action: str,
    resource_id: str,
    *,
    user_authorizer: Callable[[str, str, str], bool],
) -> bool:
    """Separate the internal worker principal from authenticated user permissions."""
    if actor_id == DESKTOP_WORKER_ACTOR:
        return action in _WORKER_ACTIONS
    return bool(user_authorizer(actor_id, action, resource_id))


def build_desktop_worker_runtime(
    runtime: TaskRuntime,
    provider_runtime: Any,
    hosted_specialists: HostedSpecialistRuntime,
    workspace: str | Path,
    *,
    owner_id_provider: Callable[[], str | None],
    max_tasks_per_cycle: int = 3,
) -> DesktopWorkerRuntime:
    """Build a serial, activation-gated worker over the desktop's exact task store."""
    if not isinstance(runtime, TaskRuntime):
        raise TypeError("runtime must be a TaskRuntime.")
    if not callable(getattr(getattr(provider_runtime, "manager", None), "current_selection", None))):
        raise TypeError("provider runtime must expose atomic current_selection().")
    if getattr(provider_runtime, "health_store", None) is None or getattr(provider_runtime, "adapter", None) is None:
        raise ValueError("provider health and adapter dependencies are required.")
    if not isinstance(hosted_specialists, HostedSpecialistRuntime):
        raise TypeError("hosted_specialists must be a HostedSpecialistRuntime.")
    if not isinstance(hosted_specialists.activation_registry, AgentActivationRegistry):
        raise TypeError("hosted activation registry is invalid.")
    if not isinstance(hosted_specialists.health_store, AgentHealthStore):
        raise TypeError("hosted agent health store is invalid.")
    if not callable(owner_id_provider):
        raise TypeError("owner_id_provider must be callable.")
    if type(max_tasks_per_cycle) is not int or not 1 <= max_tasks_per_cycle <= 3:
        raise ValueError("desktop worker batch size must be between 1 and 3.")

    root = Path(workspace).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    roles = ("research", "coding", "testing", "reporting")
    family_handlers = build_provider_specialist_handlers(
        provider_runtime.adapter,
        health_store=provider_runtime.health_store,
        provider_selection_resolver=provider_runtime.manager.current_selection,
    )
    handlers = {**family_handlers, **build_specialist_handlers(family_handlers)}
    expected_agents = set(roles) | {agent.agent_id for agent in build_specialist_agents()}
    if set(handlers) != expected_agents:
        raise RuntimeError("desktop_specialist_handler_catalog_mismatch")

    worker = SpecialistTaskWorker(
        runtime,
        worker_id="yuki-desktop-worker",
        service_actor_id=DESKTOP_WORKER_ACTOR,
        handlers=handlers,
        activation_registry=hosted_specialists.activation_registry,
        owner_id_provider=owner_id_provider,
    )
    supervisor = WorkerSupervisor(
        runtime,
        worker,
        max_tasks_per_cycle=max_tasks_per_cycle,
        recovery_limit=10,
        max_workers=1,
        agent_health_store=hosted_specialists.health_store,
    )
    return DesktopWorkerRuntime(supervisor=supervisor, hosted_specialists=hosted_specialists)
