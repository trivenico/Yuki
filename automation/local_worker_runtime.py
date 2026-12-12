"""Opt-in local wiring for Yuki's durable specialist worker runtime.

The local operator identity is a process-local trust boundary, not a hosted
multi-user authentication mechanism. Only the interactive local dashboard
should receive the operator controls.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
import threading
from typing import Mapping

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_health import AgentHealthStore
from automation.health_aware_router import HealthAwareAgentRouter
from automation.provider_health import ProviderHealthStore
from automation.specialist_worker import (
    SpecialistTaskWorker,
    build_handlers_from_provider_manager,
    build_provider_specialist_handlers,
    observe_provider_handler,
)
from automation.task_runtime import TaskRuntime
from automation.worker_supervisor import WorkerSupervisor
from automation.workflow_store import WorkflowRunStore

LOCAL_OPERATOR_ACTOR = "local-operator"
WORKER_SERVICE_ACTOR = "yuki-worker-service"

_OPERATOR_ACTIONS = frozenset({"task:create", "task:list", "task:read", "task:approve", "task:cancel"})
_WORKER_ACTIONS = frozenset({"task:complete", "task:fail", "task:recover", "task:lease:renew"})


class LocalWorkerController:
    """Explicit, single-process host lifecycle for the local specialist supervisor."""

    def __init__(self, supervisor: WorkerSupervisor):
        self._supervisor = supervisor
        self._lock = threading.RLock()
        self._stop_event = None
        self._thread = None
        self._last_error_code = None
        self._last_stopped_reason = None

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run,
                args=(stop_event,),
                name="yuki-local-specialist-worker",
                daemon=True,
            )
            self._stop_event, self._thread = stop_event, thread
            self._last_error_code = None
            self._last_stopped_reason = None
            try:
                thread.start()
            except Exception:
                # A failed host thread launch must remain visible as a failed
                # service, not look like a cleanly stopped worker.
                self._last_error_code = "worker_thread_start_failed"
                self._stop_event = None
                self._thread = None
                raise RuntimeError("worker thread could not be started.") from None
            return True

    def _run(self, stop_event) -> None:
        try:
            health = self._supervisor.run_forever(stop_event=stop_event)
            stopped_reason = getattr(health, "stopped_reason", None)
            with self._lock:
                self._last_stopped_reason = (
                    stopped_reason if isinstance(stopped_reason, str) else "unknown"
                )
                if self._last_stopped_reason == "authorization_failed":
                    self._last_error_code = "worker_authorization_failed"
                elif self._last_stopped_reason == "consecutive_error_limit":
                    self._last_error_code = "worker_error_limit_reached"
                elif self._last_stopped_reason != "stop_requested":
                    self._last_error_code = "worker_stopped_unexpectedly"
        except Exception:
            with self._lock:
                self._last_error_code = "worker_service_failed"
                self._last_stopped_reason = "supervisor_exception"

    def stop(self, *, timeout_seconds: float = 5.0) -> bool:
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                or not 0.1 <= timeout_seconds <= 30.0):
            raise ValueError("timeout_seconds must be between 0.1 and 30 seconds.")
        with self._lock:
            thread, stop_event = self._thread, self._stop_event
            if thread is None or not thread.is_alive():
                return True
            stop_event.set()
        thread.join(timeout=float(timeout_seconds))
        return not thread.is_alive()

    def status(self) -> dict:
        with self._lock:
            thread = self._thread
            alive = bool(thread is not None and thread.is_alive())
            return {
                "status": "running" if alive else ("failed" if self._last_error_code else "stopped"),
                "thread_alive": alive,
                "last_error_code": self._last_error_code,
                "stopped_reason": self._last_stopped_reason,
            }


@dataclass(frozen=True)
class LocalWorkerRuntime:
    """Specialist runtime borrowing its provider from the composition root.

    The host must stop ``controller`` before closing the provider supplied to
    ``build_local_worker_runtime``. This object intentionally does not close
    that provider: the Brain composition root owns it and may share it with
    conversation and durable-task runtimes.
    """

    runtime: TaskRuntime
    supervisor: WorkerSupervisor
    coordinator: SpecialistAgentCoordinator
    operator_actor_id: str
    approval_session_id: str
    health: AgentHealthStore
    controller: LocalWorkerController
    provider_health: ProviderHealthStore
    provider_ids: tuple[str, ...]
    provider_by_agent: Mapping[str, str]
    health_aware_routing: bool
    provider_probe: object | None = None
    manifest_store: AgentManifestStore | None = None
    activation_registry: AgentActivationRegistry | None = None

    def activate_specialist(
        self, *, actor_id: str, agent_id: str, version: str, expected_digest: str,
    ) -> dict:
        """Activate an approved manifest only against a preconfigured trusted host handler."""
        if actor_id != self.operator_actor_id:
            raise PermissionError("specialist activation is not authorized.")
        if self.manifest_store is None or self.activation_registry is None:
            raise RuntimeError("specialist activation is not configured.")
        with self.activation_registry.execution_guard():
            record = self.manifest_store.get(agent_id=agent_id, version=version)
            if record is None or record["state"] != "approved" or record["digest"] != expected_digest:
                raise ValueError("manifest_not_approved_or_digest_mismatch")
            manifest = record["manifest"]
            activation = self.activation_registry.activate(
                actor_id=actor_id, agent_id=agent_id, version=version,
                expected_digest=expected_digest,
            )
            try:
                existing = self.coordinator.agents.get(agent_id)
                if existing is None:
                    self.coordinator.register_agent(
                        actor_id=actor_id,
                        agent=SpecialistAgent(
                            agent_id=agent_id, name=manifest["name"],
                            capabilities=frozenset(manifest["capabilities"]),
                            action=manifest["action"],
                            permissions=frozenset(manifest["permissions"]),
                            enabled=True,
                        ),
                    )
                else:
                    matches_manifest = (
                        existing.name == manifest["name"]
                        and existing.capabilities == frozenset(manifest["capabilities"])
                        and existing.action == manifest["action"]
                        and existing.permissions == frozenset(manifest["permissions"])
                    )
                    if not matches_manifest:
                        raise ValueError("manifest_registry_metadata_changed; use a new agent ID")
                    self.coordinator.set_agent_enabled(
                        actor_id=actor_id, agent_id=agent_id, enabled=True,
                    )
            except Exception:
                self.activation_registry.deactivate(
                    actor_id=actor_id, agent_id=agent_id, expected_version=version,
                    expected_digest=expected_digest,
                )
                raise
            return activation
    

    def deactivate_specialist(self, *, actor_id: str, agent_id: str) -> dict:
        """Disable coordinator routing and remove the active reviewed-version pin."""
        if actor_id != self.operator_actor_id:
            raise PermissionError("specialist deactivation is not authorized.")
        if self.activation_registry is None:
            raise RuntimeError("specialist activation is not configured.")
        with self.activation_registry.execution_guard():
            active = self.activation_registry.get_active(agent_id=agent_id)
            if active is None:
                raise KeyError("specialist_not_active")
            self.coordinator.set_agent_enabled(
                actor_id=actor_id, agent_id=agent_id, enabled=False,
            )
            return self.activation_registry.deactivate(
                actor_id=actor_id, agent_id=agent_id,
                expected_version=active["version"], expected_digest=active["digest"],
            )
    

    def revoke_specialist(
        self, *, actor_id: str, reviewer_id: str, reviewer_token: str,
        agent_id: str, version: str, expected_digest: str,
    ) -> dict:
        """Revoke a reviewed manifest and immediately remove its active routing pin."""
        if actor_id != self.operator_actor_id:
            raise PermissionError("specialist revocation is not authorized.")
        if self.manifest_store is None or self.activation_registry is None:
            raise RuntimeError("specialist activation is not configured.")
        with self.activation_registry.execution_guard():
            revoked = self.manifest_store.revoke(
                reviewer_id=reviewer_id, reviewer_token=reviewer_token,
                agent_id=agent_id, version=version, expected_digest=expected_digest,
            )
            active = self.activation_registry.get_active(agent_id=agent_id)
            deactivated = False
            if active is not None and active["version"] == version and active["digest"] == expected_digest:
                # Remove the executable pin first: the catalog is already revoked,
                # so dispatch must fail closed even if coordinator metadata cleanup fails.
                self.activation_registry.deactivate(
                    actor_id=actor_id, agent_id=agent_id,
                    expected_version=version, expected_digest=expected_digest,
                )
                deactivated = True
                self.coordinator.set_agent_enabled(
                    actor_id=actor_id, agent_id=agent_id, enabled=False,
                )
            return {**revoked, "routing_deactivated": deactivated}

    def probe_provider_health(self) -> bool:
        """Explicitly probe every configured provider identity; never infer health from worker liveness."""
        if not callable(self.provider_probe):
            raise RuntimeError("provider health probe is not configured for this runtime.")
        results = []
        for provider_id in self.provider_ids:
            try:
                available = self.provider_probe(provider_id) is True
            except Exception:
                available = False
            self.provider_health.record_probe(provider_id=provider_id, available=available)
            results.append(available)
        return bool(results) and all(results)


def build_local_worker_runtime(
    workspace: str | Path,
    provider=None,
    *,
    provider_manager=None,
    provider_preferences=None,
    allow_cloud: bool = False,
    max_tasks_per_cycle: int = 3,
    max_workers: int = 2,
    health_aware_routing: bool = False,
    trusted_specialist_handlers: Mapping[str, TrustedHandlerBinding] | None = None,
    trusted_specialist_handler_roles: Mapping[str, str] | None = None,
    specialist_reviewer_id: str | None = None,
    specialist_reviewer_token: str | None = None,
) -> LocalWorkerRuntime:
    """Build shared SQLite task state and provider-backed specialists.

    ``provider`` is a borrowed dependency, not transferred ownership. The
    composition root must keep it alive while the worker can run and stop the
    controller before closing it. This factory creates no threads, scheduler,
    daemon, or automatic work; provider calls happen only after an explicit
    worker cycle.
    """
    if provider is not None and provider_manager is not None:
        raise ValueError("Pass either provider or provider_manager, not both.")
    if provider is None and provider_manager is None:
        raise ValueError("A provider or provider_manager is required.")
    if provider_manager is None and (provider_preferences is not None or allow_cloud is not False):
        raise ValueError("provider_preferences and allow_cloud require provider_manager.")
    if type(allow_cloud) is not bool:
        raise ValueError("allow_cloud must be a boolean.")
    if type(health_aware_routing) is not bool:
        raise ValueError("health_aware_routing must be a boolean.")
    if trusted_specialist_handlers is None:
        trusted_specialist_handlers = {}
    if not isinstance(trusted_specialist_handlers, Mapping):
        raise TypeError("trusted_specialist_handlers must be a mapping.")
    if trusted_specialist_handler_roles is None:
        trusted_specialist_handler_roles = {}
    if not isinstance(trusted_specialist_handler_roles, Mapping):
        raise TypeError("trusted_specialist_handler_roles must be a mapping.")
    if len(trusted_specialist_handler_roles) > 32:
        raise ValueError("trusted_specialist_handler_roles exceeds 32 bindings.")
    root = Path(workspace).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    if type(max_tasks_per_cycle) is not int or not 1 <= max_tasks_per_cycle <= 10:
        raise ValueError("max_tasks_per_cycle must be between 1 and 10.")
    if type(max_workers) is not int or not 1 <= max_workers <= 4:
        raise ValueError("max_workers must be between 1 and 4.")

    def authorize(actor_id: str, action: str, task_id: str) -> bool:
        if actor_id == LOCAL_OPERATOR_ACTOR:
            return action in _OPERATOR_ACTIONS
        if actor_id == WORKER_SERVICE_ACTOR:
            # The worker is a trusted service principal, not the task owner.
            # Grant cross-owner access only for lease-fenced execution/recovery
            # operations; operator-facing reads and mutations remain owner-bound.
            return action in _WORKER_ACTIONS or action in {
                permitted + ":any" for permitted in _WORKER_ACTIONS
            }
        return False

    database_path = str(root / "yuki_tasks.sqlite3")
    runtime = TaskRuntime(
        WorkflowRunStore(database_path),
        authorize=authorize,
    )
    coordinator = SpecialistAgentCoordinator(
        runtime,
        database_path,
        [
            SpecialistAgent(
                agent_id=role,
                name=f"Yuki {role.title()} Specialist",
                capabilities=frozenset({role, {"research": "research-analyst", "coding": "backend-engineer", "testing": "test-engineer", "reporting": "document-analyst"}[role]}),
                action="emit",
            )
            for role in ("research", "coding", "testing", "reporting")
        ],
        authorize=lambda actor_id, action, _resource: (
            actor_id == LOCAL_OPERATOR_ACTOR
            and action in {"agent:plan", "agent:dispatch", "agent:read", "agent:cancel", "agent:register", "agent:manage"}
        ),
    )
    provider_health = ProviderHealthStore(str(root / "yuki_provider_health.sqlite3"))
    provider_probe = None
    roles = ("research", "coding", "testing", "reporting")
    provider_ids = {}
    if provider_manager is not None:
        preferences = provider_preferences or {}
        current_factory = getattr(provider_manager, "current", None)
        current_info = current_factory() if callable(current_factory) else None
        selected_name = getattr(current_info, "name", None)
        registry_factory = getattr(provider_manager, "routing_registry", None)
        registry = registry_factory() if callable(registry_factory) else None
        pinned_preferences = {}
        for agent_id in roles:
            names = preferences.get(agent_id)
            if names:
                if callable(getattr(registry, "route", None)):
                    selected_route = registry.route(
                        required=("text",), preference=names,
                        allow_cloud=allow_cloud, strict_preference=True,
                    )
                    provider_ids[agent_id] = selected_route.provider
                else:
                    # Legacy/custom managers must supply an explicit single-provider
                    # preference; the first configured name is the only safe identity.
                    provider_ids[agent_id] = names[0].strip().lower()
                # Pin the identity selected for health probing and execution.
                # Later policy changes can disable this route, but cannot silently
                # move the task to a different provider in the preference list.
                pinned_preferences[agent_id] = (provider_ids[agent_id],)
            else:
                provider_ids[agent_id] = (
                    selected_name.strip().lower()
                    if isinstance(selected_name, str) and selected_name.strip()
                    else "selected"
                )
        handlers = build_handlers_from_provider_manager(
            provider_manager,
            {role: role for role in roles},
            provider_preferences=pinned_preferences,
            allow_cloud=allow_cloud,
            provider_health_store=provider_health,
            provider_ids=provider_ids,
        )
        probe_provider = getattr(provider_manager, "probe_provider", None)
        if callable(probe_provider):
            provider_probe = probe_provider
    else:
        probe = getattr(provider, "probe", None)
        provider_probe = (
            (lambda _provider_id: probe()) if callable(probe) else None
        )
        provider_ids = {agent_id: "selected" for agent_id in ("research", "coding", "testing", "reporting")}
        handlers = build_provider_specialist_handlers(provider)
        handlers = {
            agent_id: observe_provider_handler(
                handler, health_store=provider_health,
                provider_id=provider_ids[agent_id], agent_id=agent_id,
            )
            for agent_id, handler in handlers.items()
        }
    # Optional host configuration can alias a custom manifest ID to one of
    # four bounded, provider-backed handlers. The manifest can narrow this
    # authority but cannot select code, add permissions, or widen capabilities.
    role_capabilities = {
        "research": frozenset({"research", "research-analyst"}),
        "coding": frozenset({"coding", "backend-engineer"}),
        "testing": frozenset({"testing", "test-engineer"}),
        "reporting": frozenset({"reporting", "document-analyst"}),
    }
    resolved_bindings = dict(trusted_specialist_handlers)
    if set(resolved_bindings).intersection(handlers):
        raise ValueError("trusted_specialist_binding_cannot_override_builtin_handler")
    for agent_id, role in trusted_specialist_handler_roles.items():
        if (not isinstance(agent_id, str) or not agent_id.strip()
                or agent_id in handlers or agent_id in resolved_bindings):
            raise ValueError("dynamic_specialist_agent_id_invalid_or_reserved")
        if not isinstance(role, str) or role not in role_capabilities or role not in handlers:
            raise ValueError("dynamic_specialist_handler_role_not_allowed")
        resolved_bindings[agent_id] = TrustedHandlerBinding(
            handler=handlers[role],
            capabilities=role_capabilities[role],
            permissions=frozenset(),
        )
        provider_ids[agent_id] = provider_ids[role]
    manifest_store = AgentManifestStore(
        str(root / "yuki_agent_manifests.sqlite3"),
        reviewer_id=specialist_reviewer_id,
        reviewer_token=specialist_reviewer_token,
    )
    activation_registry = AgentActivationRegistry(
        str(root / "yuki_agent_activation.sqlite3"),
        manifest_store,
        resolved_bindings,
    )
    worker = SpecialistTaskWorker(
        runtime,
        worker_id="yuki-local-worker",
        service_actor_id=WORKER_SERVICE_ACTOR,
        handlers=handlers,
        activation_registry=activation_registry,
    )
    health = AgentHealthStore(str(root / "yuki_agent_health.sqlite3"))
    if health_aware_routing:
        coordinator.set_health_router(HealthAwareAgentRouter(
            coordinator, health, provider_health, provider_by_agent=provider_ids,
        ))
    supervisor = WorkerSupervisor(
        runtime,
        worker,
        max_tasks_per_cycle=max_tasks_per_cycle,
        recovery_limit=10,
        max_workers=max_workers,
        agent_health_store=health,
    )
    controller = LocalWorkerController(supervisor)
    return LocalWorkerRuntime(
        runtime=runtime,
        supervisor=supervisor,
        coordinator=coordinator,
        operator_actor_id=LOCAL_OPERATOR_ACTOR,
        approval_session_id=token_urlsafe(32),
        health=health,
        controller=controller,
        provider_health=provider_health,
        provider_ids=tuple(sorted(set(provider_ids.values()))),
        provider_by_agent=dict(provider_ids),
        health_aware_routing=health_aware_routing,
        provider_probe=provider_probe,
        manifest_store=manifest_store,
        activation_registry=activation_registry,
    )
