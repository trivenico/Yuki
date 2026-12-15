"""Composable ASGI runtime for authenticated Yuki conversations."""
from __future__ import annotations

from pathlib import Path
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


class ConversationRuntime:
    """Own the authenticated API and shared conversation application lifecycle."""

    def __init__(
        self, app: Any, application: ConversationApplicationRuntime,
        *, rate_limit_database_path: str,
        rate_limit_bucket_hasher: Callable[[str, str], str],
        owned_resources: tuple[Any, ...] = (),
    ):
        self.app = app
        limited_app = SensitiveEndpointRateLimitMiddleware(
            app, rate_limit_database_path, bucket_hasher=rate_limit_bucket_hasher,
        )
        self.web = YukiWebApplication(limited_app)
        self.application = application
        self.store = application.store
        # Close the application first, then API-owned dependencies in reverse
        # construction order. The shared owner retains failed closes for retry.
        self._lifecycle = ResourceLifecycle((*owned_resources, application))

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            await self.web(scope, receive, send)
            return
        if scope.get("type") != "lifespan":
            raise RuntimeError("ConversationRuntime supports HTTP and ASGI lifespan scopes.")
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                self.close()
                await send({"type": "lifespan.shutdown.complete"})
                return

    @property
    def _closed(self) -> bool:
        """Backward-compatible read-only shutdown state."""
        return self._lifecycle.closed

    def close(self) -> None:
        """Close the application and API-owned resources; retry failed cleanup."""
        try:
            self._lifecycle.close()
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
    owned_resources: tuple[Any, ...] = (),
) -> ConversationRuntime:
    """Build authenticated APIs around the shared conversation application core.

    Provider/auth construction belongs to the caller. API owner identity is
    always derived by the authenticated API from its session, never from config.
    """
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService.")
    if not isinstance(agent_loop, AgentExecutionLoop):
        raise TypeError("agent_loop must be an AgentExecutionLoop.")
    if memory_for_owner is not None and not callable(memory_for_owner):
        raise TypeError("memory_for_owner must be callable.")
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
            )
            # CRUD and model context share one owner-isolated store and consent.
            memory_for_owner = memory_service.context_for_owner

        application = build_conversation_application_runtime(
            config, agent_loop=agent_loop, agent_loop_for_owner=agent_loop_for_owner,
            memory_for_owner=memory_for_owner,
        )
        app = YukiConversationAPI(
            auth_service, application.conversations, tools_for_user=tools_for_user,
            provider_catalog=provider_catalog, provider_selector=provider_selector,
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
