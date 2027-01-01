"""Opt-in local wiring for Yuki's durable specialist worker runtime.

The local operator identity is a process-local trust boundary, not a hosted
multi-user authentication mechanism. Only the interactive local dashboard
should receive the operator controls.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
from pathlib import Path
from secrets import token_urlsafe

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.learning_reconciliation import LearningReconciliationWorker
from automation.learning_reconciliation_supervisor import LearningReconciliationSupervisor
from automation.maintenance_lease import SQLiteMaintenanceLeaseStore
from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_health import AgentHealthStore
from automation.provider_health import ProviderHealthStore
from automation.specialist_worker import (
    SpecialistTaskWorker,
    build_handlers_from_provider_manager,
    build_provider_specialist_handlers,
    observe_provider_handler,
)
from automation.task_runtime import TaskRuntime
from automation.specialist_catalog import build_specialist_agents, build_specialist_handlers
from automation.worker_supervisor import WorkerSupervisor
from automation.workflow_store import WorkflowRunStore
from automation.recurring_automation_store import RecurringAutomationStore
from learning.service import OwnerLearningService
from core.owner_erasure_fence import OwnerErasureFence

LOCAL_OPERATOR_ACTOR = "local-operator"
WORKER_SERVICE_ACTOR = "yuki-worker-service"

_OPERATOR_ACTIONS = frozenset({"task:create", "task:list", "task:read", "task:approve", "task:cancel", "task:learning:reconcile"})
_WORKER_ACTIONS = frozenset({
    "task:complete", "task:fail", "task:recover", "task:lease:renew",
})


@dataclass(frozen=True)
class LocalWorkerRuntime:
    runtime: TaskRuntime
    supervisor: WorkerSupervisor
    coordinator: SpecialistAgentCoordinator
    operator_actor_id: str
    approval_session_id: str
    learning_service: OwnerLearningService
    agent_health_store: AgentHealthStore
    provider_health_store: ProviderHealthStore
    activation_registry: AgentActivationRegistry | None
    learning_reconciliation_worker: LearningReconciliationWorker
    learning_reconciliation_supervisor: LearningReconciliationSupervisor
    recurring_automation_store: RecurringAutomationStore

    def start_learning_reconciliation(self) -> None:
        """Explicitly start the opt-in local learning maintenance loop."""
        self.learning_reconciliation_supervisor.start()

    def close(self) -> None:
        """Stop learning maintenance before releasing worker-owned providers."""
        self.learning_reconciliation_supervisor.stop(timeout_seconds=10.0)
        worker = getattr(self.supervisor, "worker", None)
        close = getattr(worker, "close", None)
        if callable(close):
            close()
        self.learning_reconciliation_worker.close()


def build_local_worker_runtime(
    workspace: str | Path,
    provider=None,
    *,
    provider_manager=None,
    provider_preferences=None,
    allow_cloud: bool = False,
    max_tasks_per_cycle: int = 3,
    max_workers: int = 2,
    owner_actor_id: str = LOCAL_OPERATOR_ACTOR,
    approval_session_id: str | None = None,
    agent_health_store: AgentHealthStore | None = None,
    provider_health_store: ProviderHealthStore | None = None,
    activation_registry: AgentActivationRegistry | None = None,
    agent_manifest_store: AgentManifestStore | None = None,
    erasure_fence: OwnerErasureFence | None = None,
) -> LocalWorkerRuntime:
    """Build shared SQLite task state and provider-backed specialists.

    This factory creates no threads, scheduler, daemon, or automatic work.
    Provider calls happen only after the operator explicitly runs a cycle.

    ``owner_actor_id`` and ``approval_session_id`` are trusted host inputs. A
    desktop/API host must derive them from its authenticated session, never
    from user prompts, request bodies, or workspace configuration.
    """
    if provider is not None and provider_manager is not None:
        raise ValueError("Pass either provider or provider_manager, not both.")
    if provider is None and provider_manager is None:
        raise ValueError("A provider or provider_manager is required.")
    if provider_manager is None and (provider_preferences is not None or allow_cloud is not False):
        raise ValueError("provider_preferences and allow_cloud require provider_manager.")
    if type(allow_cloud) is not bool:
        raise ValueError("allow_cloud must be a boolean.")
    if (
        not isinstance(owner_actor_id, str) or not owner_actor_id.strip()
        or len(owner_actor_id) > 200
        or any(ord(char) < 32 or ord(char) == 127 for char in owner_actor_id)
    ):
        raise ValueError("owner_actor_id must be non-empty bounded trusted text.")
    owner_actor_id = owner_actor_id.strip()
    if agent_health_store is not None and not isinstance(agent_health_store, AgentHealthStore):
        raise TypeError("agent_health_store must be an AgentHealthStore.")
    if provider_health_store is not None and not isinstance(provider_health_store, ProviderHealthStore):
        raise TypeError("provider_health_store must be a ProviderHealthStore.")
    if activation_registry is not None and not isinstance(activation_registry, AgentActivationRegistry):
        raise TypeError("activation_registry must be an AgentActivationRegistry.")
    if agent_manifest_store is not None and not isinstance(agent_manifest_store, AgentManifestStore):
        raise TypeError("agent_manifest_store must be an AgentManifestStore.")
    if activation_registry is not None and agent_manifest_store is not None:
        raise ValueError("pass activation_registry or agent_manifest_store, not both")
    if (activation_registry is not None and activation_registry.handler_bindings
            and provider_health_store is None):
        raise ValueError("non-empty activation_registry requires its shared provider_health_store")
    if approval_session_id is not None and (
        not isinstance(approval_session_id, str) or not approval_session_id.strip()
        or len(approval_session_id) > 512 or "\x00" in approval_session_id
    ):
        raise ValueError("approval_session_id must be non-empty bounded text.")
    resolved_approval_session_id = (
        approval_session_id if approval_session_id is not None else token_urlsafe(32)
    )
    root = Path(workspace).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    if erasure_fence is None:
        erasure_fence = OwnerErasureFence(root / "owner-erasure.sqlite3")
    if type(max_tasks_per_cycle) is not int or not 1 <= max_tasks_per_cycle <= 10:
        raise ValueError("max_tasks_per_cycle must be between 1 and 10.")
    if type(max_workers) is not int or not 1 <= max_workers <= 4:
        raise ValueError("max_workers must be between 1 and 4.")

    def authorize(actor_id: str, action: str, task_id: str) -> bool:
        if actor_id == owner_actor_id:
            return action in _OPERATOR_ACTIONS
        if actor_id == WORKER_SERVICE_ACTOR:
            return action in _WORKER_ACTIONS
        return False

    database_path = str(root / "yuki_tasks.sqlite3")
    if agent_health_store is None:
        agent_health_store = AgentHealthStore(str(root / "agent-health.sqlite3"))
    if provider_health_store is None:
        provider_health_store = ProviderHealthStore(str(root / "provider-health.sqlite3"))
    learning_service = OwnerLearningService(
        root / "learning", erasure_fence=erasure_fence,
    )
    approval_session_hash = hashlib.sha256(
        resolved_approval_session_id.encode("utf-8")
    ).hexdigest()

    def local_approval_session_is_live(candidate_hash: str) -> bool:
        return (
            isinstance(candidate_hash, str)
            and hmac.compare_digest(candidate_hash, approval_session_hash)
        )

    def authorize_local_task_execution(
        candidate_hash: str, task_owner: str, _task_id: str, _approval_digest: str,
    ) -> bool:
        return task_owner == owner_actor_id and local_approval_session_is_live(candidate_hash)

    runtime = TaskRuntime(
        WorkflowRunStore(database_path),
        authorize=authorize,
        learning_service=learning_service,
        learning_owner_resolver=lambda _run: owner_actor_id,
        worker_service_actor_ids=(WORKER_SERVICE_ACTOR,),
        approval_session_validator=local_approval_session_is_live,
        approval_execution_authorizer=authorize_local_task_execution,
    )
    role_names = ("research", "coding", "testing", "reporting")
    base_agents = [
        SpecialistAgent(
            agent_id=role,
            name=f"Yuki {role.title()} Generalist",
            capabilities=frozenset({role}),
            action="emit",
        )
        for role in role_names
    ]
    specialist_agents = build_specialist_agents()
    coordinator = SpecialistAgentCoordinator(
        runtime,
        database_path,
        (*base_agents, *specialist_agents),
        authorize=lambda actor_id, action, _resource: (
            actor_id == owner_actor_id
            and action in {"agent:plan", "agent:dispatch", "agent:read", "agent:cancel"}
        ),
    )
    agent_definitions = (*base_agents, *specialist_agents)
    definitions_by_id = {item.agent_id: item for item in agent_definitions}
    if activation_registry is not None and activation_registry.handler_bindings:
        handlers = {
            agent_id: binding.handler
            for agent_id, binding in activation_registry.handler_bindings.items()
        }
        if set(handlers) != set(definitions_by_id):
            raise RuntimeError("local_specialist_handler_catalog_mismatch")
    else:
        provider_ids = {role: f"local-{role}" for role in role_names}
        if provider_manager is not None:
            role_handlers = build_handlers_from_provider_manager(
                provider_manager,
                {role: role for role in role_names},
                provider_preferences=provider_preferences,
                allow_cloud=allow_cloud,
                provider_health_store=provider_health_store,
                provider_ids=provider_ids if provider_health_store is not None else None,
            )
        else:
            raw_handlers = build_provider_specialist_handlers(provider)
            role_handlers = {}
            for role, handler in raw_handlers.items():
                observed = observe_provider_handler(
                    handler, health_store=provider_health_store,
                    provider_id=provider_ids[role], agent_id=role,
                    probe=provider.is_available,
                ) if provider_health_store is not None else handler
                close = getattr(handler, "close", None)
                if callable(close):
                    observed.close = close
                role_handlers[role] = observed
        handlers = {
            **role_handlers,
            **build_specialist_handlers(role_handlers),
        }
        if agent_manifest_store is not None:
            if set(handlers) != set(definitions_by_id):
                raise RuntimeError("local_specialist_handler_catalog_mismatch")
            bindings = {
                agent_id: TrustedHandlerBinding(
                    handler=handler,
                    capabilities=definitions_by_id[agent_id].capabilities,
                    permissions=definitions_by_id[agent_id].permissions,
                )
                for agent_id, handler in handlers.items()
            }
            activation_registry = AgentActivationRegistry(
                str(root / "agent-activations.sqlite3"),
                agent_manifest_store,
                bindings,
            )
    worker = SpecialistTaskWorker(
        runtime,
        worker_id="yuki-local-worker",
        service_actor_id=WORKER_SERVICE_ACTOR,
        handlers=handlers,
        owner_id_provider=lambda: owner_actor_id,
        activation_registry=activation_registry,
    )
    learning_reconciliation_worker = LearningReconciliationWorker(
        runtime,
        owner_authorizer=lambda candidate: candidate == owner_actor_id,
        max_owners_per_run=1,
    )
    recurring_automation_store = RecurringAutomationStore(
        root / "recurring-automations.sqlite3", erasure_fence=erasure_fence,
    )
    learning_lease_store = SQLiteMaintenanceLeaseStore(
        str(root / "maintenance-leases.sqlite3"),
    )
    learning_reconciliation_supervisor = LearningReconciliationSupervisor(
        learning_reconciliation_worker,
        owner_source=lambda: (owner_actor_id,),
        interval_seconds=300,
        max_backoff_seconds=3600,
        batch_size=100,
        lease_store=learning_lease_store,
        lease_name="local-learning-reconciliation",
        lease_ttl_seconds=900,
    )
    supervisor = WorkerSupervisor(
        runtime,
        worker,
        max_tasks_per_cycle=max_tasks_per_cycle,
        recovery_limit=10,
        max_workers=max_workers,
        agent_health_store=agent_health_store,
    )
    return LocalWorkerRuntime(
        runtime=runtime,
        supervisor=supervisor,
        coordinator=coordinator,
        operator_actor_id=owner_actor_id,
        approval_session_id=resolved_approval_session_id,
        learning_service=learning_service,
        agent_health_store=agent_health_store,
        provider_health_store=provider_health_store,
        activation_registry=activation_registry,
        learning_reconciliation_worker=learning_reconciliation_worker,
        learning_reconciliation_supervisor=learning_reconciliation_supervisor,
        recurring_automation_store=recurring_automation_store,
    )
