"""Composable ASGI runtime for authenticated Yuki conversations."""
from __future__ import annotations

from typing import Any, Callable

from api.conversations import YukiConversationAPI
from api.income import AuthenticatedIncomeOpportunityAPI
from api.inference import AuthenticatedInferenceAPI
from api.evaluations import AuthenticatedEvaluationAPI
from api.mcp_management import AuthenticatedMCPManagementAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.web import YukiWebApplication
from api.owner_device_authorization import AuthenticatedOwnerDeviceAuthorizationAPI
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import SingleOwnerAuthService
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.device_pairing import DevicePairingService
from core.owner_device_authorization import OwnerDeviceAuthorizationStore
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_jobs import InferenceJobService
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_provider_registry import PreparedOAuthProviderRegistry
from core.mcp_runtime import MCPRuntimeService
from evaluation.service import EvaluationService
from learning.control_plane import LearningControlPlane
from learning.improvement_proposals import ImprovementProposalStore
from learning.proposal_review import ProposalReviewEngine
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.mission_proposals import MissionProposalStore
from automation.mission_materializer import MissionMaterializer
from automation.mission_runtime import SingleOwnerMissionRuntime
from automation.delegation_loop import DelegationLoop
from automation.independent_review_reconciliation import IndependentReviewReconciler
from automation.independent_review_successors import ReviewSuccessorProposalStore
from automation.successor_review_materializer import SuccessorReviewMaterializer
from automation.successor_review_reconciliation import SuccessorReviewReconciler


class ConversationRuntime:
    """Own the authenticated API and shared conversation application lifecycle."""

    def __init__(
        self, app: Any, application: ConversationApplicationRuntime,
        mission_runtime: SingleOwnerMissionRuntime | None = None,
    ):
        self.app = app
        self.web = YukiWebApplication(app)
        self.application = application
        self.mission_runtime = mission_runtime
        self.store = application.store
        self._closed = False
        self._shutdown_complete: bool | None = None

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
                if self.close():
                    await send({"type": "lifespan.shutdown.complete"})
                else:
                    await send({
                        "type": "lifespan.shutdown.failed",
                        "message": "specialist workers did not stop within the configured shutdown timeout",
                    })
                return

    def close(self) -> bool:
        """Signal specialist shutdown, then close backend resources once.

        Returns False when a handler did not stop within the bounded wait. The
        handler remains signalled and its lease is left for normal expiry recovery.
        """
        if self._closed:
            return self._shutdown_complete is not False
        shutdown_complete = True
        try:
            if self.mission_runtime is not None:
                shutdown_complete = self.mission_runtime.shutdown()
        except Exception:
            shutdown_complete = False
            raise
        finally:
            # Conversation/provider resources must close even if worker shutdown
            # itself raises unexpectedly. ASGI will surface the shutdown failure.
            self.application.close()
            self._closed = True
            self._shutdown_complete = shutdown_complete
        return shutdown_complete


def build_conversation_runtime(
    config: dict[str, Any],
    *,
    auth_service: SingleOwnerAuthService,
    agent_loop: AgentExecutionLoop,
    agent_loop_for_owner: Callable[[str], AgentExecutionLoop] | None = None,
    tools_for_user: Callable[[Any], list[dict[str, Any]]] | None = None,
    provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    provider_selector: Callable[[str], dict[str, Any]] | None = None,
    device_pairing: DevicePairingService | None = None,
    owner_device_authorization: OwnerDeviceAuthorizationStore | None = None,
    owner_device_poll_peer_resolver: Callable[[dict[str, Any]], str] | None = None,
    owner_device_server_origin: str | None = None,
    inference_jobs: InferenceJobService | None = None,
    income_opportunities: SQLiteIncomeOpportunityStore | None = None,
    oauth_connections: SQLiteOAuthConnectionRegistry | None = None,
    oauth_disconnect_service_for_provider: Callable[[str], Any] | None = None,
    oauth_authorization_service_for_provider: Callable[[str], Any] | None = None,
    oauth_provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    prepared_oauth_provider_registry: PreparedOAuthProviderRegistry | None = None,
    mcp_runtime: MCPRuntimeService | None = None,
    evaluation_service: EvaluationService | None = None,
    learning_control: LearningControlPlane | None = None,
    improvement_proposals: ImprovementProposalStore | None = None,
    proposal_reviews: ProposalReviewEngine | None = None,
    mission_runtime: SingleOwnerMissionRuntime | None = None,
    agent_coordinator: SpecialistAgentCoordinator | None = None,
    mission_proposals: MissionProposalStore | None = None,
    mission_draft_generator: Callable[[str], Any] | None = None,
    mission_materializer: MissionMaterializer | None = None,
    delegation_loop: DelegationLoop | None = None,
    independent_review_reconciler: IndependentReviewReconciler | None = None,
    review_successor_store: ReviewSuccessorProposalStore | None = None,
    successor_review_materializer: SuccessorReviewMaterializer | None = None,
    successor_review_reconciler: SuccessorReviewReconciler | None = None,
) -> ConversationRuntime:
    """Build authenticated APIs around the shared conversation application core.

    Provider/auth construction belongs to the caller. API owner identity is
    always derived by the authenticated API from its session, never from config.
    """
    task_runtime = None
    if not isinstance(auth_service, SingleOwnerAuthService):
        raise TypeError("auth_service must be a SingleOwnerAuthService.")
    if mission_runtime is not None:
        if not isinstance(mission_runtime, SingleOwnerMissionRuntime):
            raise TypeError("mission_runtime must be a SingleOwnerMissionRuntime")
        if any(item is not None for item in (
            agent_coordinator, mission_proposals, mission_materializer, delegation_loop,
        )):
            raise ValueError("mission_runtime cannot be combined with individual mission services")
        users = auth_service.list_users()
        if len(users) != 1 or users[0].user_id != mission_runtime.authorizer.owner_id:
            raise ValueError("mission_runtime must use the API's authenticated single owner")
        agent_coordinator = mission_runtime.coordinator
        mission_proposals = mission_runtime.proposals
        mission_materializer = mission_runtime.materializer
        delegation_loop = mission_runtime.delegation_loop
        task_runtime = mission_runtime.task_runtime
    if not isinstance(agent_loop, AgentExecutionLoop):
        raise TypeError("agent_loop must be an AgentExecutionLoop.")
    if owner_device_authorization is not None and not isinstance(owner_device_authorization, OwnerDeviceAuthorizationStore):
        raise TypeError("owner_device_authorization must be an OwnerDeviceAuthorizationStore")
    if owner_device_poll_peer_resolver is not None and not callable(owner_device_poll_peer_resolver):
        raise TypeError("owner_device_poll_peer_resolver must be callable")
    if owner_device_poll_peer_resolver is not None and owner_device_authorization is None:
        raise ValueError("owner_device_poll_peer_resolver requires owner_device_authorization")
    if owner_device_server_origin is not None and owner_device_authorization is None:
        raise ValueError("owner_device_server_origin requires owner_device_authorization")
    if owner_device_server_origin is not None:
        from core.owner_device_authorization import normalize_owner_device_server_origin
        owner_device_server_origin = normalize_owner_device_server_origin(owner_device_server_origin)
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
    if agent_coordinator is not None and not isinstance(agent_coordinator, SpecialistAgentCoordinator):
        raise TypeError("agent_coordinator must be a SpecialistAgentCoordinator")
    if mission_proposals is not None and not isinstance(mission_proposals, MissionProposalStore):
        raise TypeError("mission_proposals must be a MissionProposalStore")
    if mission_materializer is not None and not isinstance(mission_materializer, MissionMaterializer):
        raise TypeError("mission_materializer must be a MissionMaterializer")
    if delegation_loop is not None and not isinstance(delegation_loop, DelegationLoop):
        raise TypeError("delegation_loop must be a DelegationLoop")
    if independent_review_reconciler is not None and not isinstance(independent_review_reconciler, IndependentReviewReconciler):
        raise TypeError("independent_review_reconciler must be an IndependentReviewReconciler")
    if review_successor_store is not None and not isinstance(review_successor_store, ReviewSuccessorProposalStore):
        raise TypeError("review_successor_store must be a ReviewSuccessorProposalStore")
    if successor_review_materializer is not None and not isinstance(successor_review_materializer, SuccessorReviewMaterializer):
        raise TypeError("successor_review_materializer must be a SuccessorReviewMaterializer")
    if (review_successor_store is None) != (successor_review_materializer is None):
        raise ValueError("successor proposal store and task materializer must be configured together")
    if successor_review_materializer is not None and successor_review_materializer.store is not review_successor_store:
        raise ValueError("successor task materializer must use the configured proposal store")
    if successor_review_reconciler is not None and not isinstance(successor_review_reconciler, SuccessorReviewReconciler):
        raise TypeError("successor_review_reconciler must be a SuccessorReviewReconciler")
    if successor_review_reconciler is not None and successor_review_reconciler.proposal_store is not review_successor_store:
        raise ValueError("successor reconciler must use the configured proposal store")
    learning_dependencies = (learning_control, improvement_proposals, proposal_reviews)
    if any(item is not None for item in learning_dependencies) and not all(
        item is not None for item in learning_dependencies
    ):
        raise ValueError("learning control, proposal store and review engine must be configured together")
    if learning_control is not None and not isinstance(learning_control, LearningControlPlane):
        raise TypeError("learning_control must be a LearningControlPlane")
    if improvement_proposals is not None and not isinstance(improvement_proposals, ImprovementProposalStore):
        raise TypeError("improvement_proposals must be an ImprovementProposalStore")
    if proposal_reviews is not None and not isinstance(proposal_reviews, ProposalReviewEngine):
        raise TypeError("proposal_reviews must be a ProposalReviewEngine")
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
    try:
        app = YukiConversationAPI(
            auth_service, application.conversations, tools_for_user=tools_for_user,
            provider_catalog=provider_catalog, provider_selector=provider_selector,
            learning_control=learning_control,
            improvement_proposals=improvement_proposals,
            proposal_reviews=proposal_reviews,
            agent_coordinator=agent_coordinator,
            mission_proposals=mission_proposals,
            mission_draft_generator=mission_draft_generator,
            mission_materializer=mission_materializer,
            delegation_loop=delegation_loop,
            task_runtime=task_runtime,
            worker_event_store=(mission_runtime.worker_event_store if mission_runtime is not None else None),
            worker_event_owner_id=(mission_runtime.authorizer.owner_id if mission_runtime is not None else None),
            independent_review_reconciler=independent_review_reconciler,
            review_successor_store=review_successor_store,
            successor_review_materializer=successor_review_materializer,
            successor_review_reconciler=successor_review_reconciler,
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
        if owner_device_authorization is not None:
            app = AuthenticatedOwnerDeviceAuthorizationAPI(
                app, auth_service, owner_device_authorization,
                poll_peer_resolver=owner_device_poll_peer_resolver,
                canonical_server_origin=owner_device_server_origin,
                device_pairing=device_pairing,
            )
        return ConversationRuntime(app, application, mission_runtime=mission_runtime)
    except Exception:
        application.close()
        raise
