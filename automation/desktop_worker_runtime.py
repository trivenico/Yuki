"""Desktop worker composition over the authenticated desktop task store.

No worker thread or scheduler is started here. The host exposes one bounded
cycle only through the authenticated desktop controller after explicit user
action; every task and plan uses the same TaskRuntime and WorkflowRunStore.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_coordinator import SpecialistAgent
from automation.provider_health import ProviderHealthStore
from automation.specialist_catalog import build_specialist_agents, build_specialist_handlers
from automation.specialist_worker import (
    SpecialistTaskWorker,
    build_handlers_from_provider_manager,
)
from automation.task_runtime import TaskRuntime
from automation.worker_supervisor import WorkerSupervisor

DESKTOP_WORKER_ACTOR = "yuki-desktop-worker-service"
_WORKER_ACTIONS = frozenset({
    "task:complete", "task:fail", "task:recover", "task:lease:renew",
})


@dataclass(frozen=True)
class DesktopWorkerRuntime:
    supervisor: WorkerSupervisor
    provider_health_store: ProviderHealthStore
    manifest_store: AgentManifestStore
    activation_registry: AgentActivationRegistry


def authorize_desktop_task_action(
    actor_id: str,
    action: str,
    resource_id: str,
    *,
    user_authorizer: Callable[[str, str, str], bool],
) -> bool:
    """Keep internal lease actions separate from authenticated user permissions."""
    if actor_id == DESKTOP_WORKER_ACTOR:
        return action in _WORKER_ACTIONS
    return bool(user_authorizer(actor_id, action, resource_id))


def build_desktop_worker_runtime(
    runtime: TaskRuntime,
    provider_manager: Any,
    workspace: str | Path,
    *,
    owner_id_provider: Callable[[], str | None],
    max_tasks_per_cycle: int = 3,
) -> DesktopWorkerRuntime:
    """Compose specialist handlers and a bounded supervisor over an existing runtime."""
    if not isinstance(runtime, TaskRuntime):
        raise TypeError("runtime must be a TaskRuntime.")
    if provider_manager is None or not callable(
        getattr(provider_manager, "create_selected_adapter", None)
    ):
        raise TypeError("provider_manager must expose create_selected_adapter().")
    if not callable(owner_id_provider):
        raise TypeError("owner_id_provider must be callable.")
    if type(max_tasks_per_cycle) is not int or not 1 <= max_tasks_per_cycle <= 10:
        raise ValueError("max_tasks_per_cycle must be between 1 and 10.")

    root = Path(workspace).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    health_store = ProviderHealthStore(str(root / "provider-health.sqlite3"))
    roles = ("research", "coding", "testing", "reporting")
    try:
        family_handlers = build_handlers_from_provider_manager(
            provider_manager,
            {role: role for role in roles},
            allow_cloud=False,
            provider_health_store=health_store,
            provider_ids={role: "selected-provider" for role in roles},
        )
        handlers = {
            **family_handlers,
            **build_specialist_handlers(family_handlers),
        }
        agents = tuple(
            SpecialistAgent(
                agent_id=role,
                name=f"Yuki {role.title()} Generalist",
                capabilities=frozenset({role}),
                action="emit",
            )
            for role in roles
        ) + build_specialist_agents()
        bindings = {
            agent.agent_id: TrustedHandlerBinding(
                handler=handlers[agent.agent_id],
                capabilities=agent.capabilities,
                permissions=agent.permissions,
            )
            for agent in agents
        }
        # Reuse the exact manifest and activation databases consumed by the
        # authenticated hosted governance API. Local execution still uses its
        # own owner-scoped task store, but cannot bypass web-approved activation.
        manifest_store = AgentManifestStore(
            str(root / "hosted-specialist-manifests.sqlite3"),
        )
        activation_registry = AgentActivationRegistry(
            str(root / "hosted-specialist-activations.sqlite3"),
            manifest_store,
            bindings,
        )
        worker = SpecialistTaskWorker(
            runtime,
            worker_id="yuki-desktop-worker",
            service_actor_id=DESKTOP_WORKER_ACTOR,
            handlers=handlers,
            activation_registry=activation_registry,
            owner_id_provider=owner_id_provider,
        )
        supervisor = WorkerSupervisor(
            runtime,
            worker,
            max_tasks_per_cycle=max_tasks_per_cycle,
            recovery_limit=10,
            max_workers=1,
        )
        return DesktopWorkerRuntime(
            supervisor=supervisor,
            provider_health_store=health_store,
            manifest_store=manifest_store,
            activation_registry=activation_registry,
        )
    except Exception:
        # ProviderHealthStore opens and closes each SQLite connection per
        # operation; no background worker or connection survives a failed build.
        raise
