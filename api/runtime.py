"""Composable ASGI runtime for authenticated Yuki conversations."""
from __future__ import annotations

from typing import Any, Callable
from pathlib import Path

from api.conversations import YukiConversationAPI
from api.agents import AuthenticatedAgentRegistryAPI
from api.income import AuthenticatedIncomeOpportunityAPI
from api.inference import AuthenticatedInferenceAPI
from api.inference_metrics import AuthenticatedInferenceMetricsAPI
from api.learning import AuthenticatedLearningAPI
from api.memory import AuthenticatedMemoryAPI
from api.proactive_preferences import AuthenticatedProactivePreferencesAPI
from api.proactive_alerts import AuthenticatedProactiveAlertsAPI
from api.recurring_automation import AuthenticatedRecurringAutomationAPI
from api.tasks import AuthenticatedTaskAPI
from api.skill_proposals import AuthenticatedSkillProposalAPI
from learning.service import OwnerLearningService
from core.owner_memory_service import OwnerMemoryService
from api.evaluations import AuthenticatedEvaluationAPI
from api.mcp_management import AuthenticatedMCPManagementAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.specialist_tool_audit import AuthenticatedSpecialistToolAuditAPI
from api.worker_fleet import AuthenticatedWorkerFleetAPI
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.task_runtime import TaskRuntime
from automation.recurring_automation_store import RecurringAutomationStore
from automation.specialist_worker_deployment import SpecialistWorkerFleet
from automation.worker_fleet_audit import WorkerFleetAuditStore
from api.web import YukiWebApplication
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.device_agent import DeviceAgentService
from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_jobs import InferenceJobService
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.owner_erasure_fence import OwnerErasureFence
from core.oauth_provider_registry import PreparedOAuthProviderRegistry
from core.mcp_runtime import MCPRuntimeService
from evaluation.service import EvaluationService
from evaluation.inference_metrics import InferenceMetricsStore
from core.resource_lifecycle import ResourceLifecycle
from core.authorized_skill_proposals import AuthorizedSkillProposalService
from core.proactive_preferences import ProactiveNotificationPreferences
from core.proactive_alerts import ProactiveAlertStore


class ConversationRuntime:
    """Own the authenticated API and shared conversation application lifecycle."""

    def __init__(
        self,
        app: Any,
        application: ConversationApplicationRuntime,
        *,
        lifecycle: ResourceLifecycle | None = None,
    ):
        self.app = app
        self.web = YukiWebApplication(app)
        self.application = application
        self.store = application.store
        self._lifecycle = lifecycle or ResourceLifecycle((application,), stop_on_error=True)
        self._closed = False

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
                try:
                    self.close()
                except Exception:
                    # ASGI servers need an explicit failure signal. Keep the
                    # runtime open so the host can retry cleanup in its
                    # outermost finally block or a controlled recovery path.
                    await send({
                        "type": "lifespan.shutdown.failed",
                        "message": "Yuki runtime shutdown failed; owned resources remain available for retry.",
                    })
                    return
                await send({"type": "lifespan.shutdown.complete"})
                return

    def close(self) -> None:
        """Close backend resources once during graceful application shutdown."""
        if self._closed:
            return
        self._lifecycle.close()
        self._closed = self._lifecycle.closed


def build_conversation_runtime(
    config: dict[str, Any],
    *,
    auth_service: BuiltInAuthService,
    agent_loop: AgentExecutionLoop,
    agent_loop_for_owner: Callable[[str], AgentExecutionLoop] | None = None,
    tools_for_user: Callable[[Any], list[dict[str, Any]]] | None = None,
    provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    provider_selector: Callable[[str], dict[str, Any]] | None = None,
    device_pairing: DevicePairingService | None = None,
    inference_jobs: InferenceJobService | None = None,
    device_agent: DeviceAgentService | None = None,
    reservation_service: DeviceResourceReservationService | None = None,
    allow_unreserved_legacy_inference: bool = False,
    income_opportunities: SQLiteIncomeOpportunityStore | None = None,
    oauth_connections: SQLiteOAuthConnectionRegistry | None = None,
    owner_erasure_fence: OwnerErasureFence | None = None,
    oauth_disconnect_service_for_provider: Callable[[str], Any] | None = None,
    oauth_authorization_service_for_provider: Callable[[str], Any] | None = None,
    oauth_provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    prepared_oauth_provider_registry: PreparedOAuthProviderRegistry | None = None,
    mcp_runtime: MCPRuntimeService | None = None,
    evaluation_service: EvaluationService | None = None,
    inference_metrics_store: InferenceMetricsStore | None = None,
    agent_coordinator: SpecialistAgentCoordinator | None = None,
    agent_manifest_store: AgentManifestStore | None = None,
    agent_health_store: Any | None = None,
    agent_activation_registry: AgentActivationRegistry | None = None,
    learning_service: OwnerLearningService | None = None,
    memory_service: OwnerMemoryService | None = None,
    proactive_preferences: ProactiveNotificationPreferences | None = None,
    proactive_alerts: ProactiveAlertStore | None = None,
    recurring_store: RecurringAutomationStore | None = None,
    task_runtime: TaskRuntime | None = None,
    skill_proposal_service: AuthorizedSkillProposalService | None = None,
    specialist_tool_audit_store: SpecialistToolAuditStore | None = None,
    worker_fleet: SpecialistWorkerFleet | None = None,
    worker_fleet_audit_store: WorkerFleetAuditStore | None = None,
    owned_resources: tuple[Any, ...] = (),
) -> ConversationRuntime:
    """Build authenticated APIs around the shared conversation application core.

    Provider/auth construction belongs to the caller. API owner identity is
    always derived by the authenticated API from its session, never from config.
    """
    if isinstance(owned_resources, (str, bytes)):
        raise TypeError("owned_resources must be an iterable of closeable resources")
    try:
        owned_resources = tuple(owned_resources)
    except TypeError as exc:
        raise TypeError("owned_resources must be an iterable of closeable resources") from exc
    if any(resource is None for resource in owned_resources):
        raise TypeError("owned_resources cannot contain None")
    try:
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService.")
        if not isinstance(agent_loop, AgentExecutionLoop):
            raise TypeError("agent_loop must be an AgentExecutionLoop.")
        if (device_pairing is None) != (inference_jobs is None):
            raise ValueError("device_pairing and inference_jobs must be configured together")
        if type(allow_unreserved_legacy_inference) is not bool:
            raise TypeError("allow_unreserved_legacy_inference must be a boolean")
        if device_pairing is None and allow_unreserved_legacy_inference:
            raise ValueError("legacy_unreserved_mode_requires_inference_services")
        if device_pairing is not None and inference_jobs.pairing is not device_pairing:
            raise ValueError("inference_jobs must use the configured device_pairing service")
        if device_pairing is not None and reservation_service is None:
            if inference_jobs.reservation_service is not None:
                raise ValueError("exact_reservation_service_required")
            if not allow_unreserved_legacy_inference:
                raise ValueError("reservation_service_required_for_inference_runtime")
        elif reservation_service is not None and allow_unreserved_legacy_inference:
            raise ValueError("legacy_unreserved_mode_cannot_use_reservation_service")
        if reservation_service is not None:
            if not isinstance(reservation_service, DeviceResourceReservationService):
                raise TypeError("reservation_service must be a DeviceResourceReservationService")
            if device_pairing is None or reservation_service.pairing_service is not device_pairing:
                raise ValueError("reservation_service requires the exact configured device_pairing service")
            if reservation_service.auth_service is not auth_service:
                raise ValueError("reservation_service requires the exact configured auth_service")
            if inference_jobs is None:
                raise ValueError("reservation_service requires inference_jobs")
            if not inference_jobs.reservation_journal_encrypted:
                raise ValueError("reservation_service requires an encrypted inference reservation journal")
            if inference_jobs.reservation_service is not reservation_service:
                raise ValueError("inference_jobs must use the exact configured reservation_service")
        if device_agent is not None:
            if not isinstance(device_agent, DeviceAgentService):
                raise TypeError("device_agent must be a DeviceAgentService")
            if device_pairing is None or device_agent.pairing is not device_pairing:
                raise ValueError("device_agent requires the exact configured device_pairing service")
            if device_agent.inference_job_service is not inference_jobs:
                raise ValueError("device_agent requires the exact configured inference_jobs service")
            # Runtime composition is a second fail-closed boundary for callers
            # that bypass the standard launcher. No API is mounted while a
            # cross-database device revocation remains unresolved.
            recovery = device_agent.reconcile_device_revocations(limit=100)
            if recovery["deferred"]:
                raise RuntimeError("device_revocation_recovery_incomplete")
        if reservation_service is not None:
            release_recovery = inference_jobs.reconcile_pending_reservation_releases(
                reservation_service, limit=1000,
            )
            if release_recovery["remaining"]:
                raise RuntimeError("inference_reservation_release_recovery_incomplete")
        if income_opportunities is not None and not isinstance(
            income_opportunities, SQLiteIncomeOpportunityStore
        ):
            raise TypeError("income_opportunities must be a SQLiteIncomeOpportunityStore")
        if oauth_connections is not None and not isinstance(
            oauth_connections, SQLiteOAuthConnectionRegistry
        ):
            raise TypeError("oauth_connections must be a SQLiteOAuthConnectionRegistry")
        if oauth_connections is not None:
            if not isinstance(owner_erasure_fence, OwnerErasureFence):
                raise ValueError("OAuth runtime requires the shared owner_erasure_fence")
            registry_fence = oauth_connections.erasure_fence
            if registry_fence is None:
                raise ValueError("OAuth connection registry must use the shared owner erasure fence")
            if Path(registry_fence.database_path).resolve() != Path(owner_erasure_fence.database_path).resolve():
                raise ValueError("OAuth connection registry must use the runtime owner erasure fence")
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
        if inference_metrics_store is not None and not isinstance(inference_metrics_store, InferenceMetricsStore):
            raise TypeError("inference_metrics_store must be an InferenceMetricsStore")
        if agent_coordinator is not None and not isinstance(agent_coordinator, SpecialistAgentCoordinator):
            raise TypeError("agent_coordinator must be a SpecialistAgentCoordinator")
        if agent_manifest_store is not None and not isinstance(agent_manifest_store, AgentManifestStore):
            raise TypeError("agent_manifest_store must be an AgentManifestStore")
        if agent_activation_registry is not None and not isinstance(agent_activation_registry, AgentActivationRegistry):
            raise TypeError("agent_activation_registry must be an AgentActivationRegistry")
        if agent_activation_registry is not None and agent_manifest_store is None:
            raise ValueError("agent activation requires an explicit manifest catalog")
        if (agent_activation_registry is not None
                and agent_activation_registry.catalog is not agent_manifest_store):
            raise ValueError("agent activation registry must use the configured manifest catalog")
        if agent_health_store is not None and not callable(getattr(agent_health_store, "snapshot", None)):
            raise TypeError("agent_health_store must provide snapshot()")
        if agent_health_store is not None and agent_coordinator is None:
            raise ValueError("agent health API requires the specialist agent coordinator")
        if learning_service is not None and not isinstance(learning_service, OwnerLearningService):
            raise TypeError("learning_service must be an OwnerLearningService")
        if memory_service is not None and not isinstance(memory_service, OwnerMemoryService):
            raise TypeError("memory_service must be an OwnerMemoryService")
        if proactive_preferences is not None and not isinstance(proactive_preferences, ProactiveNotificationPreferences):
            raise TypeError("proactive_preferences must be ProactiveNotificationPreferences")
        if proactive_alerts is not None and not isinstance(proactive_alerts, ProactiveAlertStore):
            raise TypeError("proactive_alerts must be a ProactiveAlertStore")
        if recurring_store is not None:
            if not isinstance(recurring_store, RecurringAutomationStore):
                raise TypeError("recurring_store must be a RecurringAutomationStore")
            if owner_erasure_fence is None or recurring_store.erasure_fence is not owner_erasure_fence:
                raise ValueError("recurring_store must use the exact runtime owner erasure fence")
        if task_runtime is not None and not isinstance(task_runtime, TaskRuntime):
            raise TypeError("task_runtime must be a TaskRuntime")
        if skill_proposal_service is not None and not isinstance(skill_proposal_service, AuthorizedSkillProposalService):
            raise TypeError("skill_proposal_service must be an AuthorizedSkillProposalService")
        if specialist_tool_audit_store is not None and not isinstance(specialist_tool_audit_store, SpecialistToolAuditStore):
            raise TypeError("specialist_tool_audit_store must be a SpecialistToolAuditStore")
        if worker_fleet is not None and not isinstance(worker_fleet, SpecialistWorkerFleet):
            raise TypeError("worker_fleet must be a SpecialistWorkerFleet")
        if worker_fleet_audit_store is not None and not isinstance(worker_fleet_audit_store, WorkerFleetAuditStore):
            raise TypeError("worker_fleet_audit_store must be a WorkerFleetAuditStore")
        if (worker_fleet is None) != (worker_fleet_audit_store is None):
            raise ValueError("worker_fleet and worker_fleet_audit_store must be configured together")
        if skill_proposal_service is not None and skill_proposal_service.auth is not auth_service:
            raise ValueError("skill_proposal_service must use the exact configured auth_service")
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
    
    except Exception:
        try:
            ResourceLifecycle(owned_resources, stop_on_error=True).close()
        except Exception as cleanup_error:
            raise RuntimeError(
                "API runtime validation failed and owned resources could not be closed safely."
            ) from cleanup_error
        raise

    try:
        application = build_conversation_application_runtime(
            config, agent_loop=agent_loop, agent_loop_for_owner=agent_loop_for_owner,
            memory_for_owner=memory_service.context_for_owner if memory_service is not None else None,
        )
    except Exception:
        try:
            ResourceLifecycle(owned_resources, stop_on_error=True).close()
        except Exception as cleanup_error:
            raise RuntimeError(
                "API runtime startup failed and owned resources could not be closed safely."
            ) from cleanup_error
        raise
    lifecycle = ResourceLifecycle((*owned_resources, application), stop_on_error=True)
    try:
        app = YukiConversationAPI(
            auth_service, application.conversations, tools_for_user=tools_for_user,
            provider_catalog=provider_catalog, provider_selector=provider_selector,
        )
        if evaluation_service is not None:
            app = AuthenticatedEvaluationAPI(app, auth_service, evaluation_service)
        if learning_service is not None:
            app = AuthenticatedLearningAPI(app, auth_service, learning_service)
        if memory_service is not None:
            app = AuthenticatedMemoryAPI(app, auth_service, memory_service)
        if proactive_preferences is not None:
            app = AuthenticatedProactivePreferencesAPI(app, auth_service, proactive_preferences)
        if proactive_alerts is not None:
            app = AuthenticatedProactiveAlertsAPI(
                app, auth_service, proactive_alerts,
                task_runtime=task_runtime,
                proactive_preferences=proactive_preferences,
            )
        if recurring_store is not None:
            app = AuthenticatedRecurringAutomationAPI(app, auth_service, recurring_store)
        if task_runtime is not None:
            app = AuthenticatedTaskAPI(app, auth_service, task_runtime)
        if skill_proposal_service is not None:
            app = AuthenticatedSkillProposalAPI(app, skill_proposal_service)
        if device_pairing is not None:
            app = AuthenticatedInferenceAPI(
                app, auth_service, device_pairing, inference_jobs,
                device_agent=device_agent, reservation_service=reservation_service,
                allow_unreserved_legacy=allow_unreserved_legacy_inference,
            )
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
        # Mount last so the audit API intercepts only its own routes and
        # delegates all other HTTP and ASGI lifespan traffic to the app stack.
        if specialist_tool_audit_store is not None:
            app = AuthenticatedSpecialistToolAuditAPI(
                app, auth_service, specialist_tool_audit_store,
            )
        if worker_fleet is not None:
            app = AuthenticatedWorkerFleetAPI(
                app, auth_service, worker_fleet, worker_fleet_audit_store,
            )
        if inference_metrics_store is not None:
            app = AuthenticatedInferenceMetricsAPI(app, auth_service, inference_metrics_store)
        if (agent_coordinator is not None or agent_manifest_store is not None
                or agent_activation_registry is not None):
            app = AuthenticatedAgentRegistryAPI(
                app, auth_service, agent_coordinator,
                health_store=agent_health_store,
                agent_manifest_store=agent_manifest_store,
                agent_activation_registry=agent_activation_registry,
            )
        return ConversationRuntime(app, application, lifecycle=lifecycle)
    except Exception:
        try:
            lifecycle.close()
        except Exception as cleanup_error:
            raise RuntimeError(
                "API runtime startup failed and owned resources could not be closed safely."
            ) from cleanup_error
        raise
