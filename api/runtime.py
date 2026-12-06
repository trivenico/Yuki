"""Composable ASGI runtime for authenticated Yuki conversations."""
from __future__ import annotations

import threading
from typing import Any, Callable

from api.conversations import YukiConversationAPI
from api.recovery import AuthenticatedRecoveryAPI
from api.workspaces import AuthenticatedWorkspaceAPI
from api.workspace_oauth import AuthenticatedWorkspaceOAuthAPI
from api.workspace_oauth_authorization import AuthenticatedWorkspaceOAuthAuthorizationAPI
from api.workspace_oauth_refresh import AuthenticatedWorkspaceOAuthRefreshAPI
from api.webhook_destinations import AuthenticatedWebhookDestinationAPI
from api.recurring_automation import AuthenticatedRecurringAutomationAPI
from api.mission_quality import AuthenticatedMissionQualityAPI
from api.mission_recovery import AuthenticatedMissionRecoveryAPI, AuthenticatedMissionRecoveryOutcomeAPI
from api.mission_cycles import AuthenticatedMissionCycleAPI
from automation.mission_cycle_ledger import MissionCycleLedger
from automation.mission_cycle_notification_outbox import MissionCycleNotificationOutbox
from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_quality_gate import MissionQualityGateService
from automation.mission_recovery_intelligence import MissionRecoveryIntelligence
from automation.mission_recovery_planning import MissionRecoveryPlanningEngine
from automation.mission_recovery_outcomes import MissionRecoveryOutcomeStore
from automation.recurring_job_store import RecurringJobStore
from automation.recurring_alerts import RecurringAlertService
from core.webhook_destination_registry import SQLiteWebhookDestinationRegistry
from automation.gate_first_recovery_scheduler import GateFirstAuthenticatedRecoveryScheduler
from automation.workspace_oauth_refresh_ledger import WorkspaceOAuthRefreshLedger
from automation.provider_rate_limit_ledger import ProviderRateLimitLedger
from automation.workspace_oauth_refresh_alerts import WorkspaceOAuthRefreshAlertService
from automation.workspace_oauth_notification_outbox import WorkspaceOAuthNotificationOutbox
from api.income import AuthenticatedIncomeOpportunityAPI
from api.inference import AuthenticatedInferenceAPI
from api.evaluations import AuthenticatedEvaluationAPI
from api.mcp_management import AuthenticatedMCPManagementAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.web import YukiWebApplication
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.workspace_membership import SQLiteWorkspaceMembershipStore
from core.workspace_authorization import WorkspaceAuthorizationPolicy
from core.workspace_oauth_registry import SQLiteWorkspaceOAuthRegistry
from core.workspace_oauth_lifecycle import WorkspaceOAuthLifecycleService
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.device_pairing import DevicePairingService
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
        recovery_shutdown_event: threading.Event | None = None,
    ):
        self.app = app
        self.recovery_shutdown_event = recovery_shutdown_event or threading.Event()
        self.web = YukiWebApplication(app)
        self.application = application
        self.store = application.store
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
                self.close()
                await send({"type": "lifespan.shutdown.complete"})
                return

    def close(self) -> None:
        """Close backend resources once during graceful application shutdown."""
        if self._closed:
            return
        self.recovery_shutdown_event.set()
        self.application.close()
        self._closed = True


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
    income_opportunities: SQLiteIncomeOpportunityStore | None = None,
    oauth_connections: SQLiteOAuthConnectionRegistry | None = None,
    oauth_disconnect_service_for_provider: Callable[[str], Any] | None = None,
    oauth_authorization_service_for_provider: Callable[[str], Any] | None = None,
    oauth_provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    prepared_oauth_provider_registry: PreparedOAuthProviderRegistry | None = None,
    mcp_runtime: MCPRuntimeService | None = None,
    evaluation_service: EvaluationService | None = None,
    recovery_scheduler: GateFirstAuthenticatedRecoveryScheduler | None = None,
    recovery_authorize: Callable[[Any, str], bool] | None = None,
    recovery_max_tasks: int = 20,
    recovery_scan_limit: int = 1000,
    workspace_memberships: SQLiteWorkspaceMembershipStore | None = None,
    workspace_authorize: Callable[[Any, str, str | None], bool] | None = None,
    workspace_policy: WorkspaceAuthorizationPolicy | None = None,
    workspace_oauth_registry: SQLiteWorkspaceOAuthRegistry | None = None,
    workspace_oauth_lifecycle: WorkspaceOAuthLifecycleService | None = None,
    workspace_oauth_refresh_ledger: WorkspaceOAuthRefreshLedger | None = None,
    workspace_oauth_provider_rate_limiter: ProviderRateLimitLedger | None = None,
    workspace_oauth_refresh_alerts: WorkspaceOAuthRefreshAlertService | None = None,
    workspace_oauth_notification_outbox: WorkspaceOAuthNotificationOutbox | None = None,
    recurring_job_store: RecurringJobStore | None = None,
    recurring_alert_service: RecurringAlertService | None = None,
    mission_evidence_store: MissionEvidenceStore | None = None,
    mission_quality_gate: MissionQualityGateService | None = None,
    mission_recovery_intelligence: MissionRecoveryIntelligence | None = None,
    mission_recovery_planning: MissionRecoveryPlanningEngine | None = None,
    mission_recovery_outcomes: MissionRecoveryOutcomeStore | None = None,
    mission_cycle_ledger: MissionCycleLedger | None = None,
    mission_cycle_owner_resolver: Callable[[Any, str], str] | None = None,
    mission_cycle_notification_outbox: MissionCycleNotificationOutbox | None = None,
    webhook_destinations: SQLiteWebhookDestinationRegistry | None = None,
    webhook_secret_store: Callable[[Any, str, str, str], str] | None = None,
    webhook_secret_delete: Callable[[str], Any] | None = None,
    workspace_oauth_authorization_service_for_provider: Callable[[Any, str, str, str], Any] | None = None,
    income_authorize: Callable[[Any, str, str], bool] | None = None,
    evaluation_authorize: Callable[[Any, str, str], bool] | None = None,
) -> ConversationRuntime:
    """Build authenticated APIs around the shared conversation application core.

    Provider/auth construction belongs to the caller. API owner identity is
    always derived by the authenticated API from its session, never from config.
    """
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService.")
    if not isinstance(agent_loop, AgentExecutionLoop):
        raise TypeError("agent_loop must be an AgentExecutionLoop.")
    if (device_pairing is None) != (inference_jobs is None):
        raise ValueError("device_pairing and inference_jobs must be configured together")
    if device_pairing is not None and inference_jobs.pairing is not device_pairing:
        raise ValueError("inference_jobs must use the configured device_pairing service")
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
    if recovery_scheduler is not None and not isinstance(
        recovery_scheduler, GateFirstAuthenticatedRecoveryScheduler
    ):
        raise TypeError("recovery_scheduler must be a GateFirstAuthenticatedRecoveryScheduler")
    if recovery_authorize is not None and not callable(recovery_authorize):
        raise TypeError("recovery_authorize must be callable")
    if recurring_job_store is not None and not isinstance(recurring_job_store, RecurringJobStore):
        raise TypeError("recurring_job_store must be a RecurringJobStore")
    if (mission_evidence_store is None) != (mission_quality_gate is None):
        raise ValueError("mission_evidence_store and mission_quality_gate must be configured together")
    if mission_evidence_store is not None and not isinstance(mission_evidence_store, MissionEvidenceStore):
        raise TypeError("mission_evidence_store must be a MissionEvidenceStore")
    if mission_quality_gate is not None and not isinstance(mission_quality_gate, MissionQualityGateService):
        raise TypeError("mission_quality_gate must be a MissionQualityGateService")
    if mission_quality_gate is not None and mission_quality_gate.evidence is not mission_evidence_store:
        raise ValueError("mission_quality_gate must use the configured mission_evidence_store")
    if (mission_recovery_intelligence is None) != (mission_recovery_planning is None):
        raise ValueError("mission recovery diagnosis and planning services must be configured together")
    if mission_recovery_intelligence is not None:
        if not isinstance(mission_recovery_intelligence, MissionRecoveryIntelligence):
            raise TypeError("mission_recovery_intelligence must be a MissionRecoveryIntelligence")
        if not isinstance(mission_recovery_planning, MissionRecoveryPlanningEngine):
            raise TypeError("mission_recovery_planning must be a MissionRecoveryPlanningEngine")
        if mission_evidence_store is None or mission_recovery_intelligence.evidence is not mission_evidence_store:
            raise ValueError("mission recovery requires the configured mission_evidence_store")
        if mission_recovery_planning.diagnoses is not mission_recovery_intelligence:
            raise ValueError("mission recovery planning must use the configured diagnosis service")
    if mission_cycle_ledger is not None and not isinstance(mission_cycle_ledger, MissionCycleLedger):
        raise TypeError("mission_cycle_ledger must be a MissionCycleLedger")
    if (mission_cycle_ledger is None) != (mission_cycle_owner_resolver is None):
        raise ValueError("mission cycle ledger and trusted owner resolver must be configured together")
    if mission_cycle_ledger is not None:
        if not callable(mission_cycle_owner_resolver):
            raise TypeError("mission_cycle_owner_resolver must be callable")
        if mission_cycle_ledger.database_path != auth_service.database_path:
            raise ValueError("mission_cycle_ledger must share the authentication database")
    if mission_cycle_notification_outbox is not None:
        if not isinstance(mission_cycle_notification_outbox, MissionCycleNotificationOutbox):
            raise TypeError("mission_cycle_notification_outbox must be a MissionCycleNotificationOutbox")
        if mission_cycle_ledger is None:
            raise ValueError("mission cycle notification outbox requires mission_cycle_ledger")
        if mission_cycle_notification_outbox._path != mission_cycle_ledger.database_path:
            raise ValueError("mission cycle notification outbox must share the mission cycle database")
    if mission_recovery_outcomes is not None:
        if not isinstance(mission_recovery_outcomes, MissionRecoveryOutcomeStore):
            raise TypeError("mission_recovery_outcomes must be a MissionRecoveryOutcomeStore")
        if mission_evidence_store is None or mission_recovery_outcomes.evidence is not mission_evidence_store:
            raise ValueError("mission recovery outcomes require the configured mission_evidence_store")
        if mission_quality_gate is None or mission_recovery_outcomes.quality_gate is not mission_quality_gate:
            raise ValueError("mission recovery outcomes must use the configured mission_quality_gate")
    if recurring_job_store is not None and workspace_policy is None:
        raise ValueError("recurring automation API requires the central workspace_policy")
    if recurring_job_store is not None and recurring_job_store._authorize != workspace_policy.authorize_user:
        raise ValueError("recurring_job_store must use the configured central workspace policy")
    if recurring_alert_service is not None:
        if workspace_policy is None:
            raise ValueError("recurring alerts require the central workspace_policy")
        if not isinstance(recurring_alert_service, RecurringAlertService):
            raise TypeError("recurring_alert_service must be a RecurringAlertService")
        if recurring_job_store is None or recurring_alert_service._store is not recurring_job_store:
            raise ValueError("recurring alerts require the configured recurring_job_store")
        if recurring_alert_service._authorize != workspace_policy.authorize_user:
            raise ValueError("recurring alerts must use the configured central workspace policy")
    if workspace_memberships is not None and not isinstance(workspace_memberships, SQLiteWorkspaceMembershipStore):
        raise TypeError("workspace_memberships must be a SQLiteWorkspaceMembershipStore")
    if workspace_memberships is None and (
        workspace_authorize is not None or workspace_policy is not None
    ):
        raise ValueError("workspace authorization requires workspace_memberships")
    if workspace_memberships is not None and (
        workspace_authorize is None and workspace_policy is None
    ):
        raise ValueError("workspace_memberships requires workspace authorization")
    if workspace_memberships is not None and workspace_memberships.database_path != auth_service.database_path:
        raise ValueError("workspace_memberships must share the authentication database")
    if workspace_authorize is not None and not callable(workspace_authorize):
        raise TypeError("workspace_authorize must be callable")
    if (workspace_oauth_registry is None) != (workspace_oauth_lifecycle is None):
        raise ValueError("workspace_oauth_registry and workspace_oauth_lifecycle must be configured together")
    if workspace_oauth_registry is not None and not isinstance(
        workspace_oauth_registry, SQLiteWorkspaceOAuthRegistry
    ):
        raise TypeError("workspace_oauth_registry must be a SQLiteWorkspaceOAuthRegistry")
    if workspace_oauth_lifecycle is not None and not isinstance(
        workspace_oauth_lifecycle, WorkspaceOAuthLifecycleService
    ):
        raise TypeError("workspace_oauth_lifecycle must be a WorkspaceOAuthLifecycleService")
    if workspace_oauth_refresh_ledger is not None and not isinstance(workspace_oauth_refresh_ledger, WorkspaceOAuthRefreshLedger):
        raise TypeError("workspace_oauth_refresh_ledger must be a WorkspaceOAuthRefreshLedger")
    if workspace_oauth_provider_rate_limiter is not None and not isinstance(
        workspace_oauth_provider_rate_limiter, ProviderRateLimitLedger
    ):
        raise TypeError("workspace_oauth_provider_rate_limiter must be a ProviderRateLimitLedger")
    if workspace_oauth_provider_rate_limiter is not None and workspace_oauth_refresh_ledger is None:
        raise ValueError("provider quota dashboard requires workspace OAuth refresh controls")
    if workspace_oauth_refresh_alerts is not None and not isinstance(
        workspace_oauth_refresh_alerts, WorkspaceOAuthRefreshAlertService
    ):
        raise TypeError("workspace_oauth_refresh_alerts must be a WorkspaceOAuthRefreshAlertService")
    if workspace_oauth_refresh_alerts is not None and (
        workspace_oauth_refresh_ledger is None
        or workspace_oauth_refresh_alerts._observability._ledger is not workspace_oauth_refresh_ledger
    ):
        raise ValueError("refresh alert service must use the configured refresh ledger")
    if workspace_oauth_notification_outbox is not None and not isinstance(
        workspace_oauth_notification_outbox, WorkspaceOAuthNotificationOutbox
    ):
        raise TypeError("workspace_oauth_notification_outbox must be a WorkspaceOAuthNotificationOutbox")
    if workspace_oauth_notification_outbox is not None and (
        workspace_oauth_refresh_ledger is None
        or workspace_oauth_notification_outbox._path != workspace_oauth_refresh_ledger.database_path
    ):
        raise ValueError("notification outbox must share the configured refresh ledger database")
    if webhook_destinations is not None and not isinstance(webhook_destinations, SQLiteWebhookDestinationRegistry):
        raise TypeError("webhook_destinations must be a SQLiteWebhookDestinationRegistry")
    if (webhook_secret_store is None) != (webhook_secret_delete is None):
        raise ValueError("webhook secret store and delete callbacks must be configured together")
    if webhook_secret_store is not None and (not callable(webhook_secret_store) or not callable(webhook_secret_delete)):
        raise TypeError("webhook secret callbacks must be callable")
    if webhook_destinations is not None and (workspace_policy is None or webhook_secret_store is None):
        raise ValueError("webhook destination API requires central workspace policy and host secret-store callbacks")
    if webhook_destinations is not None and getattr(workspace_policy, "authorize_user", None) != getattr(
        webhook_destinations, "_authorize", None
    ):
        raise ValueError("webhook destination registry must use the configured central workspace policy")
    if webhook_destinations is None and webhook_secret_store is not None:
        raise ValueError("webhook secret callbacks require webhook_destinations")
    if workspace_oauth_refresh_ledger is not None and (workspace_oauth_registry is None or workspace_policy is None):
        raise ValueError("workspace OAuth refresh controls require workspace OAuth and workspace policy")
    if workspace_oauth_lifecycle is not None and workspace_oauth_lifecycle.registry is not workspace_oauth_registry:
        raise ValueError("workspace OAuth lifecycle must use the configured registry")
    if workspace_oauth_registry is not None and workspace_policy is None:
        raise ValueError("workspace OAuth API requires the central workspace_policy")
    if workspace_oauth_authorization_service_for_provider is not None:
        if workspace_oauth_registry is None:
            raise ValueError("workspace OAuth authorization requires workspace OAuth registry and lifecycle")
        if not callable(workspace_oauth_authorization_service_for_provider):
            raise TypeError("workspace OAuth authorization resolver must be callable")
    if income_authorize is not None and not callable(income_authorize):
        raise TypeError("income_authorize must be callable")
    if evaluation_authorize is not None and not callable(evaluation_authorize):
        raise TypeError("evaluation_authorize must be callable")
    if evaluation_authorize is None and workspace_authorize is not None:
        evaluation_authorize = workspace_authorize
    if workspace_policy is not None:
        if not isinstance(workspace_policy, WorkspaceAuthorizationPolicy):
            raise TypeError("workspace_policy must be a WorkspaceAuthorizationPolicy")
        if workspace_memberships is None or workspace_policy.memberships is not workspace_memberships:
            raise ValueError("workspace_policy must use the configured workspace_memberships store")
        if workspace_policy.auth is not auth_service:
            raise ValueError("workspace_policy must use the configured auth_service")
        if workspace_authorize is not None:
            raise ValueError("workspace_policy cannot be combined with workspace_authorize")
        workspace_authorize = workspace_policy.authorize_user
        if income_authorize is not None:
            raise ValueError("workspace_policy cannot be combined with income_authorize")
        income_authorize = lambda user, action, workspace_id: workspace_policy.authorize_user(
            user, action, workspace_id
        )
        if evaluation_authorize is not None:
            raise ValueError("workspace_policy cannot be combined with evaluation_authorize")
        evaluation_authorize = lambda user, action, workspace_id: workspace_policy.authorize_user(
            user, action, workspace_id
        )
        if recovery_authorize is not None:
            additional_recovery_authorize = recovery_authorize
            recovery_authorize = lambda user, workspace_id: (
                workspace_policy.authorize_user(user, "recovery:run", workspace_id)
                and additional_recovery_authorize(user, workspace_id) is True
            )
        else:
            recovery_authorize = lambda user, workspace_id: workspace_policy.authorize_user(
                user, "recovery:run", workspace_id
            )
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

    application = build_conversation_application_runtime(
        config, agent_loop=agent_loop, agent_loop_for_owner=agent_loop_for_owner,
    )
    recovery_shutdown_event = threading.Event()
    try:
        app = YukiConversationAPI(
            auth_service, application.conversations, tools_for_user=tools_for_user,
            provider_catalog=provider_catalog, provider_selector=provider_selector,
        )
        if workspace_memberships is not None:
            app = AuthenticatedWorkspaceAPI(
                app, auth_service, workspace_memberships, workspace_authorize,
            )
        if mission_evidence_store is not None:
            app = AuthenticatedMissionQualityAPI(
                app, auth_service, mission_evidence_store, mission_quality_gate,
            )
        if mission_recovery_intelligence is not None:
            app = AuthenticatedMissionRecoveryAPI(
                app, auth_service, mission_recovery_intelligence, mission_recovery_planning,
            )
        if mission_recovery_outcomes is not None:
            app = AuthenticatedMissionRecoveryOutcomeAPI(
                app, auth_service, mission_recovery_outcomes,
            )
        if mission_cycle_ledger is not None:
            app = AuthenticatedMissionCycleAPI(
                app, auth_service, mission_cycle_ledger, mission_cycle_owner_resolver,
                notification_outbox=mission_cycle_notification_outbox,
            )
        if recurring_job_store is not None:
            app = AuthenticatedRecurringAutomationAPI(
                app, auth_service, recurring_job_store, alert_service=recurring_alert_service,
            )
        if webhook_destinations is not None:
            app = AuthenticatedWebhookDestinationAPI(
                app, auth_service, webhook_destinations,
                store_secret=webhook_secret_store,
                delete_secret=webhook_secret_delete,
            )
        if workspace_oauth_registry is not None:
            app = AuthenticatedWorkspaceOAuthAPI(
                app, auth_service, workspace_oauth_registry, workspace_oauth_lifecycle,
            )
            if workspace_oauth_refresh_ledger is not None:
                app = AuthenticatedWorkspaceOAuthRefreshAPI(
                    app, auth_service, workspace_oauth_refresh_ledger,
                    rate_limiter=workspace_oauth_provider_rate_limiter,
                    alert_service=workspace_oauth_refresh_alerts,
                    notification_outbox=workspace_oauth_notification_outbox,
                )
            if workspace_oauth_authorization_service_for_provider is not None:
                app = AuthenticatedWorkspaceOAuthAuthorizationAPI(
                    app, auth_service, workspace_oauth_registry,
                    workspace_oauth_authorization_service_for_provider,
                )
        app = AuthenticatedRecoveryAPI(
            app, auth_service, recovery_scheduler,
            max_tasks=recovery_max_tasks, scan_limit=recovery_scan_limit,
            should_stop=recovery_shutdown_event.is_set,
            authorize_recovery=recovery_authorize,
        )
        if evaluation_service is not None:
            app = AuthenticatedEvaluationAPI(
                app, auth_service, evaluation_service,
                authorize_workspace=evaluation_authorize,
            )
        if device_pairing is not None:
            app = AuthenticatedInferenceAPI(app, auth_service, device_pairing, inference_jobs)
        if income_opportunities is not None:
            app = AuthenticatedIncomeOpportunityAPI(
                app, auth_service, income_opportunities,
                authorize_workspace=income_authorize,
            )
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
        return ConversationRuntime(app, application, recovery_shutdown_event)
    except Exception:
        application.close()
        raise
