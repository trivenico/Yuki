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
from api.cloud_consent import AuthenticatedCloudConsentAPI
from api.evaluations import AuthenticatedEvaluationAPI
from api.skill_proposals import AuthenticatedSkillProposalAPI
from api.mcp_management import AuthenticatedMCPManagementAPI
from api.sandbox_execution import AuthenticatedSandboxExecutionAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.web import YukiWebApplication
from core.agent_execution_loop import AgentExecutionLoop
from core.authorization import AuthorizationRequest, Principal
from core.authorization_gateway import AuthorizationGateway
from core.cloud_consent_store import CloudConsentGrantService
from core.cloud_consent_approval import SQLiteOwnerApprovalReferenceStore
from core.production_security import ProductionSecurityContext
from core.auth import BuiltInAuthService
from core.authorized_skill_proposals import AuthorizedSkillProposalService
from api.account_erasure import AuthenticatedAccountErasureAPI
from core.account_erasure_ledger import AccountErasureLedger
from core.account_erasure_scheduler import AccountErasureScheduler
from core.account_erasure_runtime import build_account_erasure_scheduler
from core.owner_memory_service import OwnerMemoryService
from automation.sandbox_execution_runtime import SandboxExecutionRuntime
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from automation.agent_deployment import AgentDeploymentSupervisor
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.event_inbox import EventInboxStore
from automation.learning_reconciliation_supervisor import LearningReconciliationSupervisor
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.resource_lifecycle import ResourceLifecycle, ResourceShutdownError, rollback_resources
from core.device_pairing import DevicePairingService
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_jobs import InferenceJobService
from core.device_resource_reservations import DeviceResourceReservationService
from core.device_revocation_reconciler import DeviceRevocationReconciler
from core.device_revocation_scheduler import DeviceRevocationScheduler
from core.device_agent import DeviceAgentService
from core.device_capacity_outbox_scheduler import DeviceCapacityOutboxScheduler
from core.inference_reservation_scheduler import InferenceReservationRecoveryScheduler
from core.http_rate_limit import SensitiveEndpointRateLimitMiddleware
from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry
from core.oauth_erasure_service import OAuthErasureService
from core.oauth_provider_registry import PreparedOAuthProviderRegistry
from core.mcp_runtime import MCPRuntimeService
from evaluation.service import EvaluationService
from providers.authorized_agent_adapter import AuthorizedProviderAgentAdapter


class ConversationRuntime:
    """Own the authenticated API and shared conversation application lifecycle."""

    def __init__(
        self, app: Any, application: ConversationApplicationRuntime,
        *, rate_limit_database_path: str,
        rate_limit_bucket_hasher: Callable[[str, str], str],
        owned_resources: tuple[Any, ...] = (),
        production_security: ProductionSecurityContext | None = None,
        account_erasure_scheduler: AccountErasureScheduler | None = None,
        auth_service: BuiltInAuthService | None = None,
        account_erasure_ledger: AccountErasureLedger | None = None,
        owner_memory_service: OwnerMemoryService | None = None,
        learning_service: Any | None = None,
        oauth_erasure_service: OAuthErasureService | None = None,
        device_pairing_service: DevicePairingService | None = None,
        device_reservation_service: DeviceResourceReservationService | None = None,
        device_revocation_scheduler: DeviceRevocationScheduler | None = None,
        device_agent_service: DeviceAgentService | None = None,
        device_capacity_scheduler: DeviceCapacityOutboxScheduler | None = None,
        inference_jobs: InferenceJobService | None = None,
        inference_reservation_scheduler: InferenceReservationRecoveryScheduler | None = None,
        learning_reconciliation_supervisor: LearningReconciliationSupervisor | None = None,
    ):
        self.app = app
        limited_app = SensitiveEndpointRateLimitMiddleware(
            app, rate_limit_database_path, bucket_hasher=rate_limit_bucket_hasher,
        )
        self.web = YukiWebApplication(limited_app)
        self.application = application
        self.production_security = production_security
        if account_erasure_scheduler is not None and not isinstance(
            account_erasure_scheduler, AccountErasureScheduler
        ):
            raise TypeError("account_erasure_scheduler_must_be_trusted_scheduler")
        self.account_erasure_scheduler = account_erasure_scheduler
        if device_pairing_service is not None and not isinstance(device_pairing_service, DevicePairingService):
            raise TypeError("device_pairing_service_must_be_device_pairing_service")
        if device_reservation_service is not None and not isinstance(device_reservation_service, DeviceResourceReservationService):
            raise TypeError("device_reservation_service_must_be_device_resource_reservation_service")
        if (device_pairing_service is None) != (device_reservation_service is None):
            raise ValueError("device_revocation_supervision_requires_pairing_and_reservation_services")
        if device_revocation_scheduler is not None and not isinstance(device_revocation_scheduler, DeviceRevocationScheduler):
            raise TypeError("device_revocation_scheduler_must_be_trusted_scheduler")
        if device_revocation_scheduler is not None and (device_pairing_service is None or device_reservation_service is None):
            raise ValueError("device_revocation_scheduler_requires_pairing_and_reservation_services")
        if device_revocation_scheduler is not None:
            reconciler = device_revocation_scheduler.reconciler
            if reconciler.pairing is not device_pairing_service or reconciler.reservations is not device_reservation_service:
                raise ValueError("device_revocation_scheduler_service_mismatch")
        if device_agent_service is not None and not isinstance(device_agent_service, DeviceAgentService):
            raise TypeError("device_agent_service_must_be_device_agent_service")
        if device_agent_service is not None and (
            device_agent_service.pairing is not device_pairing_service
            or device_agent_service.reservation_service is not device_reservation_service
        ):
            raise ValueError("device_agent_service_must_share_runtime_pairing_and_reservations")
        if device_capacity_scheduler is not None and not isinstance(
            device_capacity_scheduler, DeviceCapacityOutboxScheduler
        ):
            raise TypeError("device_capacity_scheduler_must_be_trusted_scheduler")
        if device_capacity_scheduler is not None and (
            device_agent_service is None or device_capacity_scheduler.agent is not device_agent_service
        ):
            raise ValueError("device_capacity_scheduler_service_mismatch")
        self.device_pairing_service = device_pairing_service
        self.device_reservation_service = device_reservation_service
        self.device_revocation_scheduler = device_revocation_scheduler
        self.device_agent_service = device_agent_service
        if inference_jobs is not None and not isinstance(inference_jobs, InferenceJobService):
            raise TypeError("inference_jobs_must_be_inference_job_service")
        if inference_jobs is not None and inference_jobs.reservation_service is not device_reservation_service:
            raise ValueError("inference_jobs_must_share_runtime_reservation_service")
        if inference_reservation_scheduler is not None and not isinstance(
            inference_reservation_scheduler, InferenceReservationRecoveryScheduler
        ):
            raise TypeError("inference_reservation_scheduler_must_be_trusted_scheduler")
        if inference_reservation_scheduler is not None and inference_reservation_scheduler.jobs is not inference_jobs:
            raise ValueError("inference_reservation_scheduler_service_mismatch")
        self.device_capacity_scheduler = device_capacity_scheduler
        self.inference_jobs = inference_jobs
        self.inference_reservation_scheduler = inference_reservation_scheduler
        if learning_reconciliation_supervisor is not None and not isinstance(
            learning_reconciliation_supervisor, LearningReconciliationSupervisor
        ):
            raise TypeError("learning_reconciliation_supervisor_must_be_trusted_supervisor")
        self.learning_reconciliation_supervisor = learning_reconciliation_supervisor
        self._background_services_closed = (
            account_erasure_scheduler is None
            and device_revocation_scheduler is None
            and device_capacity_scheduler is None
            and inference_reservation_scheduler is None
            and learning_reconciliation_supervisor is None
        )
        self._started = False
        self.auth_service = auth_service
        self.account_erasure_ledger = account_erasure_ledger
        self.owner_memory_service = owner_memory_service
        self.learning_service = learning_service
        if oauth_erasure_service is not None and not isinstance(oauth_erasure_service, OAuthErasureService):
            raise TypeError("oauth_erasure_service_must_be_oauth_erasure_service")
        if oauth_erasure_service is not None and oauth_erasure_service.work_fence_store is not application.store:
            raise ValueError("oauth_erasure_requires_same_trusted_conversation_fence_store")
        self.oauth_erasure_service = oauth_erasure_service
        self.store = application.store
        # Close the application first, then API-owned dependencies in reverse
        # construction order. The shared owner retains failed closes for retry.
        self._lifecycle = ResourceLifecycle(
            (*owned_resources, application), stop_on_error=True,
        )

    def configure_account_erasure_supervision(
        self,
        *,
        worker_id: str,
        interval_seconds: float = 30.0,
        request_limit: int = 20,
        retry_failed_requests: bool = False,
        knowledge_service: Any | None = None,
        oauth_erasure_service: OAuthErasureService | None = None,
        device_pairing_service: Any | None = None,
        artifact_registry: Any | None = None,
    ) -> AccountErasureScheduler:
        """Opt in to host-owned erasure processing before ASGI startup.

        The host supplies a stable workload identity and any optional adapters.
        The factory rejects mismatched owner-work fences before a scheduler is
        attached. Unavailable downstream stages remain blocked, never complete.
        """
        if self._started:
            raise RuntimeError("account_erasure_supervision_must_be_configured_before_startup")
        if self.account_erasure_scheduler is not None:
            raise RuntimeError("account_erasure_supervision_already_configured")
        if self.auth_service is None or self.account_erasure_ledger is None:
            raise RuntimeError("account_erasure_runtime_dependencies_unavailable")
        scheduler = build_account_erasure_scheduler(
            ledger=self.account_erasure_ledger,
            auth_service=self.auth_service,
            conversation_store=self.application.store,
            worker_id=worker_id,
            owner_memory_service=self.owner_memory_service,
            learning_service=self.learning_service,
            knowledge_service=knowledge_service,
            oauth_erasure_service=(
                self.oauth_erasure_service if oauth_erasure_service is None
                else oauth_erasure_service
            ),
            device_pairing_service=device_pairing_service,
            artifact_registry=artifact_registry,
            interval_seconds=interval_seconds,
            request_limit=request_limit,
            retry_failed_requests=retry_failed_requests,
        )
        self.account_erasure_scheduler = scheduler
        self._background_services_closed = False
        return scheduler

    def configure_device_revocation_supervision(self, *, interval_seconds: float = 15.0, batch_size: int = 100) -> DeviceRevocationScheduler:
        """Attach trusted recovery before ASGI startup using runtime-owned services."""
        if self._started:
            raise RuntimeError("device_revocation_supervision_must_be_configured_before_startup")
        if self.device_revocation_scheduler is not None:
            raise RuntimeError("device_revocation_supervision_already_configured")
        if self.device_pairing_service is None or self.device_reservation_service is None:
            raise RuntimeError("device_revocation_runtime_dependencies_unavailable")
        reconciler = DeviceRevocationReconciler(
            self.device_pairing_service, self.device_reservation_service,
            batch_size=batch_size,
        )
        scheduler = DeviceRevocationScheduler(reconciler, interval_seconds=interval_seconds)
        self.device_revocation_scheduler = scheduler
        self._background_services_closed = False
        return scheduler

    def configure_device_capacity_recovery(
        self, *, interval_seconds: float = 15.0,
    ) -> DeviceCapacityOutboxScheduler:
        """Opt in to host-owned outbox recovery before ASGI startup."""
        if self._started:
            raise RuntimeError("device_capacity_recovery_must_be_configured_before_startup")
        if self.device_capacity_scheduler is not None:
            raise RuntimeError("device_capacity_recovery_already_configured")
        if self.device_agent_service is None:
            raise RuntimeError("device_agent_runtime_dependency_unavailable")
        scheduler = DeviceCapacityOutboxScheduler(
            self.device_agent_service, interval_seconds=interval_seconds,
        )
        self.device_capacity_scheduler = scheduler
        self._background_services_closed = False
        return scheduler

    def configure_inference_reservation_recovery(
        self, *, interval_seconds: float = 15.0, batch_size: int = 100,
    ) -> InferenceReservationRecoveryScheduler:
        """Attach bounded reservation saga recovery before ASGI startup."""
        if self._started:
            raise RuntimeError("inference_reservation_recovery_must_be_configured_before_startup")
        if self.inference_reservation_scheduler is not None:
            raise RuntimeError("inference_reservation_recovery_already_configured")
        if self.inference_jobs is None or self.inference_jobs.reservation_service is None:
            raise RuntimeError("inference_reservation_runtime_dependency_unavailable")
        scheduler = InferenceReservationRecoveryScheduler(
            self.inference_jobs, interval_seconds=interval_seconds, batch_size=batch_size,
        )
        self.inference_reservation_scheduler = scheduler
        self._background_services_closed = False
        return scheduler

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            if (
                self.production_security is not None
                and scope.get("method") == "GET"
                and scope.get("path") == "/health/ready"
            ):
                try:
                    self.production_security.verify_audit_integrity()
                    status = 200
                    payload = {"status": "ready", "checks": {"authorization_audit": "ok"}}
                except Exception:
                    status = 503
                    payload = {"status": "not_ready", "checks": {"authorization_audit": "failed"}}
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
                    if self.account_erasure_scheduler is not None:
                        await self.account_erasure_scheduler.start()
                    if self.device_revocation_scheduler is not None:
                        await self.device_revocation_scheduler.start()
                    if self.device_capacity_scheduler is not None:
                        await self.device_capacity_scheduler.start()
                    if self.inference_reservation_scheduler is not None:
                        await self.inference_reservation_scheduler.start()
                    # Learning reconciliation starts last: account erasure and
                    # device recovery services are already live before it can
                    # consume owner-scoped task events.
                    if self.learning_reconciliation_supervisor is not None:
                        self.learning_reconciliation_supervisor.start()
                    self._started = True
                    await send({"type": "lifespan.startup.complete"})
                except Exception:
                    try:
                        await self.aclose()
                    except Exception:
                        pass
                    await send({
                        "type": "lifespan.startup.failed",
                        "message": "trusted_background_service_startup_failed",
                    })
                    return
            elif message["type"] == "lifespan.shutdown":
                await self.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return

    @property
    def _closed(self) -> bool:
        """Backward-compatible read-only shutdown state."""
        return self._lifecycle.closed

    async def aclose(self) -> None:
        """Drain async host services before closing application-owned resources."""
        scheduler_errors = []
        if not self._background_services_closed:
            for scheduler in (
                self.learning_reconciliation_supervisor,
                self.inference_reservation_scheduler, self.device_capacity_scheduler,
                self.device_revocation_scheduler, self.account_erasure_scheduler,
            ):
                if scheduler is None:
                    continue
                try:
                    if scheduler is self.learning_reconciliation_supervisor:
                        await scheduler.aclose()
                    else:
                        await scheduler.close()
                except Exception as exc:
                    scheduler_errors.append(exc)
            self._background_services_closed = not scheduler_errors
        try:
            self.close()
        except Exception:
            if scheduler_errors:
                raise RuntimeError("API and background service shutdown failed") from scheduler_errors[0]
            raise
        if scheduler_errors:
            raise RuntimeError("trusted background service shutdown failed") from scheduler_errors[0]

    def close(self) -> None:
        """Close sync resources; async host services require aclose()/ASGI lifespan."""
        if not self._background_services_closed:
            raise RuntimeError("async_runtime_shutdown_required_for_background_services")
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
    device_reservations: DeviceResourceReservationService | None = None,
    learning_reconciliation_supervisor: LearningReconciliationSupervisor | None = None,
    device_agent: DeviceAgentService | None = None,
    income_opportunities: SQLiteIncomeOpportunityStore | None = None,
    oauth_connections: SQLiteOAuthConnectionRegistry | None = None,
    oauth_disconnect_service_for_provider: Callable[[str], Any] | None = None,
    oauth_authorization_service_for_provider: Callable[[str], Any] | None = None,
    oauth_provider_catalog: Callable[[], list[dict[str, Any]]] | None = None,
    prepared_oauth_provider_registry: PreparedOAuthProviderRegistry | None = None,
    mcp_runtime: MCPRuntimeService | None = None,
    evaluation_service: EvaluationService | None = None,
    skill_proposal_service: AuthorizedSkillProposalService | None = None,
    agent_coordinator: SpecialistAgentCoordinator | None = None,
    agent_manifest_store: AgentManifestStore | None = None,
    agent_health_store: AgentHealthStore | None = None,
    agent_activation_registry: AgentActivationRegistry | None = None,
    agent_deployment_supervisor: AgentDeploymentSupervisor | None = None,
    specialist_tool_audit_store: SpecialistToolAuditStore | None = None,
    event_inbox_store: EventInboxStore | None = None,
    sandbox_execution_runtime: SandboxExecutionRuntime | None = None,
    authorization_gateway: AuthorizationGateway | None = None,
    cloud_consent_grant_service: CloudConsentGrantService | None = None,
    cloud_consent_approval_store: SQLiteOwnerApprovalReferenceStore | None = None,
    production_security: ProductionSecurityContext | None = None,
    require_central_authorization: bool = False,
    knowledge_search_enabled: bool = False,
    owned_resources: tuple[Any, ...] = (),
    account_erasure_scheduler: AccountErasureScheduler | None = None,
    account_erasure_ledger: AccountErasureLedger | None = None,
    oauth_erasure_service: OAuthErasureService | None = None,
    semantic_embedder_for_owner: Callable[[str], Any | None] | None = None,
) -> ConversationRuntime:
    """Build authenticated APIs around the shared conversation application core.

    Provider/auth construction belongs to the caller. API owner identity is
    always derived by the authenticated API from its session, never from config.
    """
    if account_erasure_scheduler is not None and not isinstance(
        account_erasure_scheduler, AccountErasureScheduler
    ):
        raise TypeError("account_erasure_scheduler_must_be_trusted_scheduler")
    if account_erasure_ledger is not None and not isinstance(
        account_erasure_ledger, AccountErasureLedger
    ):
        raise TypeError("account_erasure_ledger_must_be_trusted_ledger")
    if semantic_embedder_for_owner is not None and not callable(semantic_embedder_for_owner):
        raise TypeError("semantic_embedder_for_owner_must_be_callable")
    if semantic_embedder_for_owner is not None and memory_consent_store is None:
        raise ValueError("semantic_memory_requires_explicit_owner_consent_store")
    if skill_proposal_service is not None and not isinstance(skill_proposal_service, AuthorizedSkillProposalService):
        raise TypeError("skill_proposal_service_must_be_authorized_skill_proposal_service")
    if skill_proposal_service is not None and skill_proposal_service.auth is not auth_service:
        raise ValueError("skill_proposal_service_must_use_runtime_auth_service")
    if type(require_central_authorization) is not bool:
        raise TypeError("require_central_authorization must be a boolean")
    if type(knowledge_search_enabled) is not bool:
        raise TypeError("knowledge_search_enabled must be a boolean")
    if knowledge_search_enabled and not require_central_authorization:
        raise ValueError("knowledge_search_requires_central_authorization")
    if authorization_gateway is not None and not isinstance(authorization_gateway, AuthorizationGateway):
        raise TypeError("authorization_gateway must be an AuthorizationGateway")
    if cloud_consent_approval_store is not None and not isinstance(
        cloud_consent_approval_store, SQLiteOwnerApprovalReferenceStore
    ):
        raise TypeError("cloud_consent_approval_store_must_be_trusted_store")
    if (cloud_consent_grant_service is None) != (cloud_consent_approval_store is None):
        raise ValueError("cloud_consent_service_and_approval_store_must_be_composed_together")
    if cloud_consent_grant_service is not None:
        if not isinstance(cloud_consent_grant_service, CloudConsentGrantService):
            raise TypeError("cloud_consent_grant_service_must_be_trusted_service")
        if production_security is None or not require_central_authorization:
            raise ValueError("cloud_consent_requires_trusted_production_security")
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
            tools_for_user, memory_for_owner, memory_consent_store, learning_service,
            device_pairing, inference_jobs, device_reservations, income_opportunities, oauth_connections,
            oauth_disconnect_service_for_provider, oauth_authorization_service_for_provider,
            oauth_provider_catalog, prepared_oauth_provider_registry, evaluation_service,
            agent_manifest_store, agent_health_store, agent_activation_registry,
            agent_deployment_supervisor, specialist_tool_audit_store, event_inbox_store,
            learning_reconciliation_supervisor,
        )):
            raise ValueError("production_runtime_feature_requires_shared_central_authorization")
        trusted_loop_factory = agent_loop_for_owner
        if knowledge_search_enabled:
            # This fixed schema exposes no owner, workspace, source or scope selector.
            tools_for_user = lambda _user: [{
                "type": "function",
                "function": {
                    "name": "knowledge_search",
                    "description": "Search published Knowledge sources available to the authenticated owner.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "minLength": 1, "maxLength": 2000},
                            "limit": {"type": "integer", "minimum": 1, "maximum": 5},
                        },
                        "required": ["query"],
                        "additionalProperties": False,
                    },
                },
            }]

        def agent_loop_for_owner(owner_id: str) -> AgentExecutionLoop:
            loop = trusted_loop_factory(owner_id)
            if not isinstance(loop, AgentExecutionLoop):
                raise TypeError("agent_loop_for_owner must return an AgentExecutionLoop")
            guarded = loop.guarded_tool_runtime
            if guarded.authorization_gateway is not authorization_gateway:
                raise ValueError("owner_agent_loop_not_bound_to_shared_authorization_gateway")
            if knowledge_search_enabled and (
                "knowledge_search" not in guarded.tool_names
                or "knowledge_search" not in guarded.context_required_tool_names
            ):
                raise ValueError("owner_agent_loop_missing_context_required_knowledge_search")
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
    if (device_pairing is None) != (inference_jobs is None):
        raise ValueError("device_pairing and inference_jobs must be configured together")
    if inference_jobs is not None and not isinstance(inference_jobs, InferenceJobService):
        raise TypeError("inference_jobs must be an InferenceJobService")
    if device_pairing is not None and inference_jobs.pairing is not device_pairing:
        raise ValueError("inference_jobs must use the configured device_pairing service")
    if inference_jobs is not None and not inference_jobs.encryption_enabled:
        raise ValueError("hosted inference jobs require authenticated payload encryption")
    if device_reservations is not None and not isinstance(
        device_reservations, DeviceResourceReservationService
    ):
        raise TypeError("device_reservations must be a DeviceResourceReservationService")
    if device_reservations is not None:
        if inference_jobs is None:
            raise ValueError("device_reservations_require_inference_jobs")
        if inference_jobs.reservation_service is not device_reservations:
            raise ValueError("inference_jobs_must_use_configured_device_reservations")
        if device_pairing is None:
            raise ValueError("device_reservations_require_device_pairing")
        device_reservations.bind_pairing_service(device_pairing)
        # Recover reserve-before-bind intents before any worker can claim jobs.
        inference_jobs.reconcile_pending_reservation_intents(limit=1000)
        # Recover terminal-job release intents committed by a previous process.
        inference_jobs.reconcile_pending_reservation_operations(limit=1000)
    if device_agent is not None:
        if not isinstance(device_agent, DeviceAgentService):
            raise TypeError("device_agent_must_be_device_agent_service")
        if device_pairing is None or device_reservations is None:
            raise ValueError("device_agent_requires_pairing_and_reservations")
        if device_agent.pairing is not device_pairing:
            raise ValueError("device_agent_must_share_device_pairing")
        if device_agent.reservation_service is not device_reservations:
            raise ValueError("device_agent_must_share_device_reservations")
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
                semantic_embedder_for_owner=semantic_embedder_for_owner,
            )
            # CRUD and model context share one owner-isolated store and consent.
            memory_for_owner = memory_service.context_for_owner

        application = build_conversation_application_runtime(
            config, agent_loop=agent_loop, agent_loop_for_owner=agent_loop_for_owner,
            memory_for_owner=memory_for_owner,
        )
        if oauth_connections is not None:
            # OAuth metadata writes share the same durable owner fence as
            # conversations; reject a separately-bound fence domain.
            oauth_connections.bind_owner_work_fence_store(application.store)
        # Erasure adapters must consult the exact durable owner-work fence
        # used by conversation writes. Bind the runtime-owned store here,
        # after it exists, and reject conflicting pre-bound stores rather
        # than allowing independently fenced data domains.
        for service_name, service in (
            ("owner_memory_service", memory_service),
            ("learning_service", learning_service),
        ):
            if service is None or not hasattr(service, "work_fence_store"):
                continue
            configured_fence_store = service.work_fence_store
            if configured_fence_store is not None and configured_fence_store is not application.store:
                raise ValueError(f"{service_name}_must_share_conversation_owner_work_fence")
            service.work_fence_store = application.store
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
        if cloud_consent_grant_service is not None:
            app = AuthenticatedCloudConsentAPI(
                app, auth_service, cloud_consent_grant_service, production_security,
                cloud_consent_approval_store,
            )
        if skill_proposal_service is not None:
            app = AuthenticatedSkillProposalAPI(app, skill_proposal_service)
        if evaluation_service is not None:
            app = AuthenticatedEvaluationAPI(app, auth_service, evaluation_service)
        if device_pairing is not None:
            app = AuthenticatedInferenceAPI(
                app, auth_service, device_pairing, inference_jobs,
                device_agent=device_agent,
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
        workspace_value = config.get("workspace")
        if not isinstance(workspace_value, (str, Path)) or not str(workspace_value).strip():
            raise ValueError("workspace is required for the account-erasure ledger")
        if account_erasure_ledger is None:
            if account_erasure_scheduler is not None:
                raise ValueError("account_erasure_scheduler_requires_explicit_shared_ledger")
            erasure_ledger = AccountErasureLedger(
                Path(workspace_value).expanduser() / "account-erasure.sqlite3"
            )
        else:
            erasure_ledger = account_erasure_ledger
        if account_erasure_scheduler is not None and (
            getattr(account_erasure_scheduler.supervisor, "ledger", None) is not erasure_ledger
        ):
            raise ValueError("account_erasure_scheduler_must_share_runtime_ledger")
        # The intake is mounted only after authenticated conversation APIs have
        # been composed. It records owner-bound requests and revokes local
        # sessions; later stages remain the responsibility of the trusted
        # service-identity supervisor, never a public HTTP dispatch route.
        app = AuthenticatedAccountErasureAPI(app, auth_service, erasure_ledger)
        return ConversationRuntime(
            app, application,
            rate_limit_database_path=auth_service.database_path,
            rate_limit_bucket_hasher=auth_service.rate_limit_bucket_hash,
            owned_resources=tuple(owned_resources),
            production_security=(production_security if require_central_authorization else None),
            account_erasure_scheduler=account_erasure_scheduler,
            auth_service=auth_service,
            account_erasure_ledger=erasure_ledger,
            owner_memory_service=memory_service,
            learning_service=learning_service,
            oauth_erasure_service=oauth_erasure_service,
            device_pairing_service=device_pairing,
            device_reservation_service=device_reservations,
            device_agent_service=device_agent,
            inference_jobs=inference_jobs,
            learning_reconciliation_supervisor=learning_reconciliation_supervisor,
        )
    except Exception as startup_error:
        resources = tuple(owned_resources) + ((application,) if application is not None else ())
        rollback_resources(startup_error, resources, stop_on_error=True)
        # Tell the outer launcher that ownership was accepted and rollback was
        # attempted here, including when cleanup had to be retained for retry.
        try:
            setattr(startup_error, "yuki_owned_resources_rolled_back", True)
        except Exception:
            pass
        raise
