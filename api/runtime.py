"""Composable ASGI runtime for authenticated Yuki conversations."""
from __future__ import annotations

from typing import Any, Callable

from api.conversations import YukiConversationAPI
from api.agents import AuthenticatedAgentRegistryAPI
from api.income import AuthenticatedIncomeOpportunityAPI
from api.inference import AuthenticatedInferenceAPI
from api.device_tasks import AuthenticatedDeviceTaskAPI
from api.device_capabilities import AuthenticatedDeviceCapabilityAPI
from api.evaluations import AuthenticatedEvaluationAPI
from api.mcp_management import AuthenticatedMCPManagementAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.web import YukiWebApplication
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from automation.agent_deployment import AgentDeploymentSupervisor
from automation.specialist_worker_deployment import SpecialistWorkerDeployment
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.resource_lifecycle import ResourceLifecycle, ResourceShutdownError
from core.device_pairing import DevicePairingService
from core.device_agent import DeviceAgentService
from core.device_task_queue import DeviceTaskQueue
from core.device_capability_grants import DeviceCapabilityGrantStore
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_jobs import InferenceJobService
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_provider_registry import PreparedOAuthProviderRegistry
from core.mcp_runtime import MCPRuntimeService
from evaluation.service import EvaluationService


class ConversationRuntime:
    """Own the authenticated API and shared conversation application lifecycle."""

    def __init__(
        self, app: Any, application: ConversationApplicationRuntime,
        *, owned_resources: tuple[Any, ...] = (),
        specialist_worker_deployment: SpecialistWorkerDeployment | None = None,
    ):
        self.app = app
        self.web = YukiWebApplication(app)
        self.application = application
        self.store = application.store
        self.specialist_worker_deployment = specialist_worker_deployment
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

    def specialist_worker_health(self) -> dict:
        """Report process liveness without starting or reconciling workers."""
        if self.specialist_worker_deployment is None:
            return {"status": "not_configured"}
        return self.specialist_worker_deployment.health()

    def start_specialist_workers(self) -> dict:
        """Explicit host/operator action; API construction never starts workers."""
        if self.specialist_worker_deployment is None:
            raise RuntimeError("specialist_worker_deployment_not_configured")
        return self.specialist_worker_deployment.start()

    def stop_specialist_workers(self) -> dict:
        """Request cooperative worker shutdown through the injected host adapter."""
        if self.specialist_worker_deployment is None:
            raise RuntimeError("specialist_worker_deployment_not_configured")
        return self.specialist_worker_deployment.stop()

    def close(self) -> None:
        """Stop explicitly managed workers before closing resources they may use."""
        if self.specialist_worker_deployment is not None:
            try:
                worker_status = self.specialist_worker_deployment.stop()
            except KeyError:
                worker_status = {"status": "stopped"}
            if not isinstance(worker_status, dict) or worker_status.get("status") != "stopped":
                raise RuntimeError("specialist_workers_still_stopping")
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
    tools_for_user: Callable[[Any], list[dict[str, Any]]] | None = None,
    provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    provider_selector: Callable[[str], dict[str, Any]] | None = None,
    device_pairing: DevicePairingService | None = None,
    device_agent: DeviceAgentService | None = None,
    inference_jobs: InferenceJobService | None = None,
    device_task_queue: DeviceTaskQueue | None = None,
    device_capability_grants: DeviceCapabilityGrantStore | None = None,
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
    specialist_worker_deployment: SpecialistWorkerDeployment | None = None,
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
    if device_pairing is not None and inference_jobs.pairing is not device_pairing:
        raise ValueError("inference_jobs must use the configured device_pairing service")
    if device_task_queue is not None and not isinstance(device_task_queue, DeviceTaskQueue):
        raise TypeError("device_task_queue must be a DeviceTaskQueue")
    if device_task_queue is not None and (device_pairing is None or device_task_queue.pairing is not device_pairing):
        raise ValueError("device_task_queue must use the configured device pairing service")
    if device_capability_grants is not None:
        if not isinstance(device_capability_grants, DeviceCapabilityGrantStore):
            raise TypeError("device_capability_grants must be a DeviceCapabilityGrantStore")
        if device_pairing is None or device_capability_grants.database_path != device_pairing.database_path:
            raise ValueError("device_capability_grants must share the configured device database")
        if device_task_queue is None or device_task_queue.capability_authorizer is not device_capability_grants:
            raise ValueError("device_task_queue must use the configured capability grant store")
    if device_agent is not None and not isinstance(device_agent, DeviceAgentService):
        raise TypeError("device_agent must be a DeviceAgentService")
    if device_agent is not None and (device_pairing is None or device_agent.pairing is not device_pairing):
        raise ValueError("device_agent must use the configured device_pairing service")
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
    if (specialist_worker_deployment is not None
            and not isinstance(specialist_worker_deployment, SpecialistWorkerDeployment)):
        raise TypeError("specialist_worker_deployment must be a SpecialistWorkerDeployment")
    if specialist_worker_deployment is not None:
        if agent_coordinator is None or agent_activation_registry is None:
            raise ValueError("specialist worker deployment requires the configured coordinator and activation registry")
        if specialist_worker_deployment.worker.activation_registry is not agent_activation_registry:
            raise ValueError("specialist worker deployment must use the configured activation registry")
        if specialist_worker_deployment.supervisor.runtime is not agent_coordinator.runtime:
            raise ValueError("specialist worker deployment must share the coordinator task runtime")
        if agent_health_store is None:
            raise ValueError("specialist worker deployment requires the configured agent health store")
        if specialist_worker_deployment.supervisor.agent_health_store is not agent_health_store:
            raise ValueError("specialist worker deployment must use the configured agent health store")
    if agent_deployment_supervisor is not None and not isinstance(agent_deployment_supervisor, AgentDeploymentSupervisor):
        raise TypeError("agent_deployment_supervisor must be an AgentDeploymentSupervisor")
    if agent_deployment_supervisor is not None and agent_activation_registry is None:
        raise ValueError("agent deployment supervisor requires an activation registry")
    if (agent_deployment_supervisor is not None
            and agent_deployment_supervisor.activation_registry is not agent_activation_registry):
        raise ValueError("agent deployment supervisor must use the configured activation registry")
    if agent_deployment_supervisor is not None and agent_coordinator is None:
        raise ValueError("agent deployment API requires the specialist agent coordinator")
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
    for resource in owned_resources:
        if resource is None or not callable(getattr(resource, "close", None)):
            raise TypeError("each owned resource must expose close()")

    application = build_conversation_application_runtime(
        config, agent_loop=agent_loop, agent_loop_for_owner=agent_loop_for_owner,
        memory_for_owner=memory_for_owner,
    )
    try:
        app = YukiConversationAPI(
            auth_service, application.conversations, tools_for_user=tools_for_user,
            provider_catalog=provider_catalog, provider_selector=provider_selector,
            memory_consent_store=memory_consent_store,
        )
        if evaluation_service is not None:
            app = AuthenticatedEvaluationAPI(app, auth_service, evaluation_service)
        if device_pairing is not None:
            app = AuthenticatedInferenceAPI(app, auth_service, device_pairing, inference_jobs, device_agent=device_agent)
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
        if agent_coordinator is not None:
            app = AuthenticatedAgentRegistryAPI(
                app, auth_service, agent_coordinator,
                health_store=agent_health_store,
                agent_manifest_store=agent_manifest_store,
                agent_activation_registry=agent_activation_registry,
                agent_deployment_supervisor=agent_deployment_supervisor,
            )
        if device_capability_grants is not None:
            app = AuthenticatedDeviceCapabilityAPI(app, auth_service, device_capability_grants)
        if device_task_queue is not None:
            app = AuthenticatedDeviceTaskAPI(app, auth_service, device_task_queue)
        return ConversationRuntime(
            app, application, owned_resources=tuple(owned_resources),
            specialist_worker_deployment=specialist_worker_deployment,
        )
    except Exception:
        try:
            application.close()
        except Exception:
            pass
        for resource in reversed(tuple(owned_resources)):
            close = getattr(resource, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        raise
