"""Composable ASGI runtime for authenticated Yuki conversations."""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
from typing import Any, Callable

from api.conversations import YukiConversationAPI
from api.agents import AuthenticatedAgentRegistryAPI
from api.specialist_tool_audit import AuthenticatedSpecialistToolAuditAPI
from api.events import AuthenticatedEventInboxAPI
from api.income import AuthenticatedIncomeOpportunityAPI
from api.inference import AuthenticatedInferenceAPI
from api.evaluations import AuthenticatedEvaluationAPI
from api.mcp_management import AuthenticatedMCPManagementAPI
from api.sandbox_execution import AuthenticatedSandboxExecutionAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.web import YukiWebApplication
from core.agent_execution_loop import AgentExecutionLoop
from core.authorization import AuthorizationRequest, Principal
from core.authorization_gateway import AuthorizationGateway
from core.production_security import ProductionSecurityContext
from core.auth import BuiltInAuthService
from core.owner_memory_service import OwnerMemoryService
from automation.sandbox_execution_runtime import SandboxExecutionRuntime
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from automation.agent_deployment import AgentDeploymentSupervisor
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.event_inbox import EventInboxStore
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.resource_lifecycle import ResourceLifecycle, ResourceShutdownError, rollback_resources
from core.device_pairing import DevicePairingService
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_jobs import InferenceJobService
from core.http_rate_limit import SensitiveEndpointRateLimitMiddleware
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_provider_registry import PreparedOAuthProviderRegistry
from core.mcp_runtime import MCPRuntimeService
from evaluation.service import EvaluationService
from providers.authorized_agent_adapter import AuthorizedProviderAgentAdapter
from core.storage_health_supervisor import StorageHealthSupervisor
from core.storage_health_composition import build_conversation_storage_health_supervisor


class ConversationRuntime:
    """Own the authenticated API and shared conversation application lifecycle."""

    def __init__(
        self, app: Any, application: ConversationApplicationRuntime,
        *, rate_limit_database_path: str,
        rate_limit_bucket_hasher: Callable[[str, str], str],
        owned_resources: tuple[Any, ...] = (),
        production_security: ProductionSecurityContext | None = None,
        storage_health_supervisor: StorageHealthSupervisor | None = None,
    ):
        self.app = app
        limited_app = SensitiveEndpointRateLimitMiddleware(
            app, rate_limit_database_path, bucket_hasher=rate_limit_bucket_hasher,
        )
        self.web = YukiWebApplication(limited_app)
        self.application = application
        self.production_security = production_security
        if storage_health_supervisor is not None and not isinstance(
            storage_health_supervisor, StorageHealthSupervisor
        ):
            raise TypeError("storage_health_supervisor_must_be_storage_health_supervisor")
        self.storage_health_supervisor = storage_health_supervisor
        self._storage_health_started = False
        self.store = application.store
        # Close the application first, then API-owned dependencies in reverse
        # construction order. The shared owner retains failed closes for retry.
        self._lifecycle = ResourceLifecycle((*owned_resources, application))

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            if (
                self.production_security is not None
                and scope.get("method") == "GET"
                and scope.get("path") == "/health/ready"
            ):
                checks = {}
                try:
                    self.production_security.verify_audit_integrity()
                    checks["authorization_audit"] = "ok"
                except Exception:
                    checks["authorization_audit"] = "failed"
                if self.storage_health_supervisor is None:
                    checks["storage_routes"] = "not_configured"
                else:
                    try:
                        storage_results = self.storage_health_supervisor.snapshot()
                        storage_ok = bool(storage_results) and all(
                            result.healthy is True for result in storage_results
                        )
                        checks["storage_routes"] = "ok" if storage_ok else "failed"
                    except Exception:
                        checks["storage_routes"] = "failed"
                ready = all(value == "ok" for value in checks.values())
                status = 200 if ready else 503
                payload = {
                    "status": "ready" if ready else "not_ready",
                    "checks": checks,
                }
                body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                await send({
                    "type": "http.response.start",
                    "status": status,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"cache-control", b"no-store"),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
            await self.web(scope, receive, send)
            return
        if scope.get("type") != "lifespan":
            raise RuntimeError("ConversationRuntime supports HTTP and ASGI lifespan scopes.")
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                try:
                    self.start()
                except Exception as exc:
                    try:
                        self.close()
                    except Exception as cleanup_error:
                        add_note = getattr(exc, "add_note", None)
                        if callable(add_note):
                            add_note("Startup cleanup remains retryable: " + type(cleanup_error).__name__)
                    await send({
                        "type": "lifespan.startup.failed",
                        "message": "Yuki runtime startup failed: " + type(exc).__name__,
                    })
                    return
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                self.close()
                await send({"type": "lifespan.shutdown.complete"})
                return

    @property
    def _closed(self) -> bool:
        """Backward-compatible read-only shutdown state."""
        return self._lifecycle.closed

    def start(self) -> None:
        """Start mandatory runtime health monitoring before accepting requests."""
        if self._storage_health_started:
            raise RuntimeError("conversation_runtime_already_started")
        if self.storage_health_supervisor is not None:
            results = self.storage_health_supervisor.start()
            if not results or any(result.healthy is not True for result in results):
                # Keep the monitor alive so an operator can inspect/recover;
                # ASGI startup still fails and shutdown must stop it first.
                raise RuntimeError("storage_health_initial_check_failed")
        self._storage_health_started = True

    def _stop_storage_health(self) -> None:
        if self.storage_health_supervisor is not None:
            if not self.storage_health_supervisor.stop():
                raise RuntimeError("storage_health_monitor_did_not_stop_resources_must_remain_open")

    def close(self) -> None:
        """Stop monitoring before closing resources; retry failed cleanup."""
        try:
            self._lifecycle.close(
                before_close=(self._stop_storage_health if self.storage_health_supervisor is not None else None)
            )
        except ResourceShutdownError as exc:
            raise RuntimeError(
                "API shutdown resource cleanup failed; successful cleanup is retained for retry."
            ) from exc


def build_conversation_runtime(
    config: dict[str, Any],
    *,
    auth_service: BuiltInAuthService,
    agent_loop: AgentExecutionLoop,
    agent_loop_for_owner: Callable[[str], AgentExecutionLoop] | None = None,
    memory_for_owner: Callable[[str], Any] | None = None,
    memory_consent_store: Any | None = None,
    memory_operation_coordinator: Any | None = None,
    learning_service: Any | None = None,
    tools_for_user: Callable[[Any], list[dict[str, Any]]] | None = None,
    provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    provider_selector: Callable[[str], dict[str, Any]] | None = None,
    device_pairing: DevicePairingService | None = None,
    inference_jobs: InferenceJobService | None = None,
    income_opportunities: SQLiteIncomeOpportunityStore | None = None,
    oauth_connections: SQLiteOAuthConnectionRegistry | None = None,
    oauth_disconnect_service_for_provider: Callable[[str], Any] | None = None,
    oauth_authorization_service_for_provider: Callable[[str], Any] | None = None,
    oauth_provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    prepared_oauth_provider_registry: PreparedOAuthProviderRegistry | None = None,
    mcp_runtime: MCPRuntimeService | None = None,
    evaluation_service: EvaluationService | None = None,
    agent_coordinator: SpecialistAgentCoordinator | None = None,
    agent_manifest_store: AgentManifestStore | None = None,
    agent_health_store: AgentHealthStore | None = None,
    agent_activation_registry: AgentActivationRegistry | None = None,
    agent_deployment_supervisor: AgentDeploymentSupervisor | None = None,
    specialist_tool_audit_store: SpecialistToolAuditStore | None = None,
    event_inbox_store: EventInboxStore | None = None,
    sandbox_execution_runtime: SandboxExecutionRuntime | None = None,
    authorization_gateway: AuthorizationGateway | None = None,
    production_security: ProductionSecurityContext | None = None,
    require_central_authorization: bool = False,
    owned_resources: tuple[Any, ...] = (),
    storage_health_supervisor: StorageHealthSupervisor | None = None,
) -> ConversationRuntime:
    """Build authenticated APIs around the shared conversation application core.

    Provider/auth construction belongs to the caller. API owner identity is
    always derived by the authenticated API from its session, never from config.
    """
    if storage_health_supervisor is not None and not isinstance(
        storage_health_supervisor, StorageHealthSupervisor
    ):
        raise TypeError("storage_health_supervisor_must_be_storage_health_supervisor")
    if type(require_central_authorization) is not bool:
        raise TypeError("require_central_authorization must be a boolean")
    if authorization_gateway is not None and not isinstance(authorization_gateway, AuthorizationGateway):
        raise TypeError("authorization_gateway must be an AuthorizationGateway")
    if production_security is not None and not isinstance(production_security, ProductionSecurityContext):
        raise TypeError("production_security must be a ProductionSecurityContext")
    if require_central_authorization:
        if production_security is None:
            raise ValueError("production_runtime_requires_security_context")
        if authorization_gateway is None:
            authorization_gateway = production_security.authorization_gateway
        if authorization_gateway is not production_security.authorization_gateway:
            raise ValueError("production_runtime_security_context_gateway_mismatch")
        if agent_loop_for_owner is None:
            raise ValueError("production_runtime_requires_owner_scoped_authorized_agent_loops")
        # Until the corresponding adapters are composed, do not expose independent
        # execution surfaces that could bypass the shared gateway.
        if mcp_runtime is not None:
            raise ValueError("production_mcp_runtime_requires_shared_central_authorization")
        if agent_coordinator is not None:
            raise ValueError("production_specialist_coordinator_requires_shared_central_authorization")
        if sandbox_execution_runtime is not None:
            raise ValueError("production_sandbox_runtime_requires_shared_central_authorization")
        if any(value is not None for value in (
            tools_for_user, memory_for_owner, memory_consent_store,
            memory_operation_coordinator, learning_service,
            device_pairing, inference_jobs, income_opportunities, oauth_connections,
            oauth_disconnect_service_for_provider, oauth_authorization_service_for_provider,
            oauth_provider_catalog, prepared_oauth_provider_registry, evaluation_service,
            agent_manifest_store, agent_health_store, agent_activation_registry,
            agent_deployment_supervisor, specialist_tool_audit_store, event_inbox_store,
        )):
            raise ValueError("production_runtime_feature_requires_shared_central_authorization")
        trusted_loop_factory = agent_loop_for_owner

        def agent_loop_for_owner(owner_id: str) -> AgentExecutionLoop:
            loop = trusted_loop_factory(owner_id)
            if not isinstance(loop, AgentExecutionLoop):
                raise TypeError("agent_loop_for_owner must return an AgentExecutionLoop")
            guarded = loop.guarded_tool_runtime
            if guarded.authorization_gateway is not authorization_gateway:
                raise ValueError("owner_agent_loop_not_bound_to_shared_authorization_gateway")
            principal = guarded.principal
            expected_principal = production_security.require_actor(owner_id)
            if not isinstance(principal, Principal) or principal != expected_principal:
                raise ValueError("owner_agent_loop_principal_mismatch")
            if guarded.policy_revision != production_security.policy_revision:
                raise ValueError("owner_agent_loop_policy_revision_mismatch")
            provider_adapter = loop.model
            if not isinstance(provider_adapter, AuthorizedProviderAgentAdapter):
                raise ValueError("owner_agent_loop_requires_authorized_provider_adapter")
            if provider_adapter.authorization_gateway is not authorization_gateway:
                raise ValueError("owner_provider_adapter_not_bound_to_shared_authorization_gateway")
            if provider_adapter.principal != principal:
                raise ValueError("owner_provider_adapter_principal_mismatch")
            if provider_adapter.policy_revision != production_security.policy_revision:
                raise ValueError("owner_provider_adapter_policy_revision_mismatch")
            if loop.stream_model is not None and (
                getattr(loop.stream_model, "__self__", None) is not provider_adapter
                or getattr(loop.stream_model, "__func__", None)
                is not AuthorizedProviderAgentAdapter.stream_model
            ):
                raise ValueError("owner_stream_model_not_bound_to_authorized_provider_adapter")
            return loop
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService.")
    if not isinstance(agent_loop, AgentExecutionLoop):
        raise TypeError("agent_loop must be an AgentExecutionLoop.")
    if memory_for_owner is not None and not callable(memory_for_owner):
        raise TypeError("memory_for_owner must be callable.")
    if memory_consent_store is not None and memory_operation_coordinator is None:
        raise ValueError("authenticated_memory_requires_owner_operation_coordinator")
    if memory_operation_coordinator is not None and memory_consent_store is None:
        raise ValueError("memory_operation_coordinator_requires_memory_consent_store")
    if (device_pairing is None) != (inference_jobs is None):
        raise ValueError("device_pairing and inference_jobs must be configured together")
    if inference_jobs is not None and not isinstance(inference_jobs, InferenceJobService):
        raise TypeError("inference_jobs must be an InferenceJobService")
    if device_pairing is not None and inference_jobs.pairing is not device_pairing:
        raise ValueError("inference_jobs must use the configured device_pairing service")
    if inference_jobs is not None and not inference_jobs.encryption_enabled:
        raise ValueError("hosted inference jobs require authenticated payload encryption")
    if income_opportunities is not None and not isinstance(
        income_opportunities, SQLiteIncomeOpportunityStore
    ):
        raise TypeError("income_opportunities must be a SQLiteIncomeOpportunityStore")
    if oauth_connections is not None and not isinstance(
        oauth_connections, SQLiteOAuthConnectionRegistry
    ):
        raise TypeError("oauth_connections must be a SQLiteOAuthConnectionRegistry")
    if prepared_oauth_provider_registry is not None:
        if not isinstance(prepared_oauth_provider_registry, PreparedOAuthProviderRegistry):
            raise TypeError("prepared_oauth_provider_registry must be a PreparedOAuthProviderRegistry")
        if oauth_authorization_service_for_provider is not None or oauth_provider_catalog is not None:
            raise ValueError("prepared OAuth registry cannot be combined with explicit OAuth resolver or catalog")
        oauth_authorization_service_for_provider = (
            prepared_oauth_provider_registry.authorization_service_for_provider
        )
        oauth_provider_catalog = prepared_oauth_provider_registry.provider_catalog
    if mcp_runtime is not None and not isinstance(mcp_runtime, MCPRuntimeService):
        raise TypeError("mcp_runtime must be an MCPRuntimeService")
    if evaluation_service is not None and not isinstance(evaluation_service, EvaluationService):
        raise TypeError("evaluation_service must be an EvaluationService")
    if agent_coordinator is not None and not isinstance(agent_coordinator, SpecialistAgentCoordinator):
        raise TypeError("agent_coordinator must be a SpecialistAgentCoordinator")
    if agent_manifest_store is not None and not isinstance(agent_manifest_store, AgentManifestStore):
        raise TypeError("agent_manifest_store must be an AgentManifestStore")
    if agent_health_store is not None and not isinstance(agent_health_store, AgentHealthStore):
        raise TypeError("agent_health_store must be an AgentHealthStore")
    if agent_activation_registry is not None and not isinstance(agent_activation_registry, AgentActivationRegistry):
        raise TypeError("agent_activation_registry must be an AgentActivationRegistry")
    if agent_activation_registry is not None and agent_manifest_store is None:
        raise ValueError("agent activation requires an explicit manifest catalog")
    if (agent_activation_registry is not None
            and agent_activation_registry.catalog is not agent_manifest_store):
        raise ValueError("agent activation registry must use the configured manifest catalog")
    if agent_deployment_supervisor is not None and not isinstance(agent_deployment_supervisor, AgentDeploymentSupervisor):
        raise TypeError("agent_deployment_supervisor must be an AgentDeploymentSupervisor")
    if agent_deployment_supervisor is not None and agent_activation_registry is None:
        raise ValueError("agent deployment supervisor requires an activation registry")
    if (agent_deployment_supervisor is not None
            and agent_deployment_supervisor.activation_registry is not agent_activation_registry):
        raise ValueError("agent deployment supervisor must use the configured activation registry")
    if agent_deployment_supervisor is not None and agent_coordinator is None:
        raise ValueError("agent deployment API requires the specialist agent coordinator")
    if specialist_tool_audit_store is not None and not isinstance(
        specialist_tool_audit_store, SpecialistToolAuditStore
    ):
        raise TypeError("specialist_tool_audit_store must be a SpecialistToolAuditStore")
    if event_inbox_store is not None and not isinstance(event_inbox_store, EventInboxStore):
        raise TypeError("event_inbox_store must be an EventInboxStore")
    if sandbox_execution_runtime is not None and not isinstance(sandbox_execution_runtime, SandboxExecutionRuntime):
        raise TypeError("sandbox_execution_runtime must be a SandboxExecutionRuntime")
    if agent_manifest_store is not None and agent_coordinator is None:
        raise ValueError("agent manifest API requires the specialist agent coordinator")
    if agent_activation_registry is not None and agent_coordinator is None:
        raise ValueError("agent activation API requires the specialist agent coordinator")
    if agent_health_store is not None and agent_coordinator is None:
        raise ValueError("agent health API requires the specialist agent coordinator")
    if mcp_runtime is not None and oauth_connections is None:
        raise ValueError("MCP management requires the OAuth connection registry")
    if (oauth_connections is None) != (oauth_disconnect_service_for_provider is None):
        raise ValueError("oauth_connections and disconnect service resolver must be configured together")
    if oauth_authorization_service_for_provider is not None and oauth_connections is None:
        raise ValueError("OAuth authorization requires the OAuth connection registry")
    if oauth_authorization_service_for_provider is not None and not callable(oauth_authorization_service_for_provider):
        raise TypeError("oauth_authorization_service_for_provider must be callable")
    if oauth_provider_catalog is not None and not callable(oauth_provider_catalog):
        raise TypeError("oauth_provider_catalog must be callable")
    if oauth_provider_catalog is not None and oauth_authorization_service_for_provider is None:
        raise ValueError("OAuth provider catalog requires authorization service configuration")

    if not isinstance(owned_resources, (tuple, list)):
        raise TypeError("owned_resources must be a tuple or list of closeable resources")
    if sandbox_execution_runtime is not None and all(
        resource is not sandbox_execution_runtime for resource in owned_resources
    ):
        owned_resources = (*owned_resources, sandbox_execution_runtime)
    for resource in owned_resources:
        if resource is None or not callable(getattr(resource, "close", None)):
            raise TypeError("each owned resource must expose close()")

    application = None
    try:
        memory_service = None
        if memory_consent_store is not None:
            workspace_value = config.get("workspace")
            if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
                raise ValueError("workspace is required when authenticated memory is enabled")
            memory_service = OwnerMemoryService(
                Path(workspace_value).expanduser() / "owner-memory",
                memory_consent_store,
                operation_coordinator=memory_operation_coordinator,
            )
            # CRUD and model context share one owner-isolated store and consent.
            memory_for_owner = memory_service.context_for_owner

        application = build_conversation_application_runtime(
            config, agent_loop=agent_loop, agent_loop_for_owner=agent_loop_for_owner,
            memory_for_owner=memory_for_owner,
        )
        effective_storage_health_supervisor = storage_health_supervisor
        if effective_storage_health_supervisor is None:
            effective_storage_health_supervisor = build_conversation_storage_health_supervisor(
                application.store,
                auth_service,
                task_runtime=(agent_coordinator.runtime if agent_coordinator is not None else None),
                specialist_coordinator=agent_coordinator,
                owner_coordinator=memory_operation_coordinator,
            )
        provider_selection_authorizer = None
        if require_central_authorization and provider_selector is not None:
            def provider_selection_authorizer(user, provider_name: str) -> None:
                principal = production_security.require_actor(user.user_id)
                fingerprint = hashlib.sha256(provider_name.encode("utf-8")).hexdigest()
                authorization_gateway.require(AuthorizationRequest(
                    principal=principal,
                    action="inference:provider:select",
                    resource="provider-selection:sha256:" + fingerprint,
                    risk="high",
                    expected_policy_revision=production_security.policy_revision,
                ))
        app = YukiConversationAPI(
            auth_service, application.conversations, tools_for_user=tools_for_user,
            provider_catalog=provider_catalog, provider_selector=provider_selector,
            provider_selection_authorizer=provider_selection_authorizer,
            memory_consent_store=memory_consent_store,
            memory_service=memory_service,
            learning_service=learning_service,
        )
        if evaluation_service is not None:
            app = AuthenticatedEvaluationAPI(app, auth_service, evaluation_service)
        if device_pairing is not None:
            app = AuthenticatedInferenceAPI(app, auth_service, device_pairing, inference_jobs)
        if income_opportunities is not None:
            app = AuthenticatedIncomeOpportunityAPI(app, auth_service, income_opportunities)
        if oauth_connections is not None:
            app = AuthenticatedOAuthConnectionAPI(
                app, auth_service, oauth_connections,
                oauth_disconnect_service_for_provider,
            )
            if oauth_authorization_service_for_provider is not None:
                app = AuthenticatedOAuthAuthorizationAPI(
                    app, auth_service, oauth_connections,
                    oauth_authorization_service_for_provider,
                    provider_catalog=oauth_provider_catalog,
                )
        if mcp_runtime is not None:
            app = AuthenticatedMCPManagementAPI(
                app, auth_service, oauth_connections, mcp_runtime,
            )
        if sandbox_execution_runtime is not None:
            app = AuthenticatedSandboxExecutionAPI(
                app, auth_service, sandbox_execution_runtime.submission_service,
                workspace=str(sandbox_execution_runtime.sandbox.workspace),
                allowed_images=tuple(sandbox_execution_runtime.sandbox.allowed_images),
            )
        if agent_coordinator is not None:
            app = AuthenticatedAgentRegistryAPI(
                app, auth_service, agent_coordinator,
                health_store=agent_health_store,
                agent_manifest_store=agent_manifest_store,
                agent_activation_registry=agent_activation_registry,
                agent_deployment_supervisor=agent_deployment_supervisor,
            )
        if specialist_tool_audit_store is not None:
            app = AuthenticatedSpecialistToolAuditAPI(
                app, auth_service, specialist_tool_audit_store,
            )
        if event_inbox_store is not None:
            app = AuthenticatedEventInboxAPI(app, auth_service, event_inbox_store)
        return ConversationRuntime(
            app, application,
            rate_limit_database_path=auth_service.database_path,
            rate_limit_bucket_hasher=auth_service.rate_limit_bucket_hash,
            owned_resources=tuple(owned_resources),
            production_security=(production_security if require_central_authorization else None),
            storage_health_supervisor=effective_storage_health_supervisor,
        )
    except Exception as startup_error:
        resources = tuple(owned_resources) + ((application,) if application is not None else ())
        rollback_resources(startup_error, resources)
        # Tell the outer launcher that ownership was accepted and rollback was
        # attempted here, including when cleanup had to be retained for retry.
        try:
            setattr(startup_error, "yuki_owned_resources_rolled_back", True)
        except Exception:
            pass
        raise
