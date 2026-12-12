"""Composable ASGI runtime for authenticated Yuki conversations."""
from __future__ import annotations

from typing import Any, Callable
import asyncio
import math
import threading
import weakref

from api.conversations import YukiConversationAPI
from api.approval_recovery import AuthenticatedApprovalRecoveryAPI
from api.task_tool_recovery import AuthenticatedTaskToolRecoveryAPI
from api.conversation_tool_recovery import AuthenticatedConversationToolRecoveryAPI
from api.agent_tasks import AuthenticatedAgentTaskAPI
from api.income import AuthenticatedIncomeOpportunityAPI
from api.inference import AuthenticatedInferenceAPI
from api.evaluations import AuthenticatedEvaluationAPI
from api.mcp_management import AuthenticatedMCPManagementAPI
from api.mcp_recovery import AuthenticatedMCPRecoveryAPI
from api.oauth_connections import AuthenticatedOAuthConnectionAPI
from api.oauth_authorization import AuthenticatedOAuthAuthorizationAPI
from api.web import YukiWebApplication
from api.recurring import AuthenticatedRecurringAutomationAPI
from api.workflows import AuthenticatedWorkflowAPI
from api.coding_execution import AuthenticatedCodingExecutionAPI
from api.coding_execution_history import AuthenticatedCodingExecutionHistoryAPI
from api.coding_tasks import AuthenticatedCodingTaskAPI
from api.agents import AuthenticatedAgentRegistryAPI
from api.worker_fleet import AuthenticatedWorkerFleetAPI
from api.specialist_tool_audit import AuthenticatedSpecialistToolAuditAPI
from api.sandbox_docker_delivery_reconciliation import AuthenticatedDockerDeliveryReconciliationAPI
from api.memory_management import AuthenticatedMemoryManagementAPI
from automation.specialist_worker_deployment import SpecialistWorkerFleet
from automation.worker_fleet_audit import WorkerFleetAuditStore
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.specialist_incident_scheduler import SpecialistIncidentSchedulerDeployment
from automation.workflow_store import WorkflowRunStore
from automation.agent_coordinator import SpecialistAgentCoordinator
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from automation.provider_health import ProviderHealthStore
from core.coding_task_execution import CodingTaskExecutionStore
from core.coding_tasks import CodingTaskStore
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.proactive_alerts import ProactiveAlertStore
from automation.notification_checkpoint_archive import NotificationReconciliationCheckpointArchiver
from automation.recovery_rehearsal_evidence import RecoveryRehearsalEvidenceVerifier
from automation.recovery_rehearsal_producer import RecoveryRehearsalEvidenceProducer
from automation.recovery_archive_retention import RecoveryArchiveRetentionMonitor
from core.notification_preferences import NotificationPreferenceStore
from core.specialist_incident_subscriptions import SpecialistIncidentSubscriptionStore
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
from core.mcp_provider_receipt_store import SQLiteMCPProviderReceiptStore
from evaluation.service import EvaluationService
from companion.owner_memory_factory import OwnerMemoryFactory
from core.approval_recovery import ApprovalRecoveryScanner
from core.structured_tool_approvals import StructuredToolApprovalService
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from core.task_tool_recovery import TaskToolRecoveryService
from core.conversation_tool_recovery import ConversationToolRecoveryService
from core.conversation_tool_recovery_audit import SQLiteConversationToolRecoveryAuditLog
from core.task_plan_recovery import TaskPlanRecoveryService
from core.task_execution_runtime import TaskExecutionRuntime
from core.task_worker_deployment import TaskWorkerDeployment
from core.executive import ExecutivePlanner
from core.task_result_context_provider import TaskResultContextProvider
from core.token_usage import TokenUsageTracker
from providers.agent_adapter import ProviderAgentAdapter
from automation.recurring_job_store import RecurringJobStore


class ConversationRuntime:
    """Own the authenticated API and shared conversation application lifecycle."""

    def __init__(self, app: Any, application: ConversationApplicationRuntime, incident_scheduler_deployment: SpecialistIncidentSchedulerDeployment | None = None, *, task_execution_runtime: TaskExecutionRuntime | None = None, task_plan_recovery_service: TaskPlanRecoveryService | None = None, task_worker_deployment: TaskWorkerDeployment | None = None, request_drain_timeout_seconds: float = 30.0):
        self.app = app
        self.web = YukiWebApplication(app)
        self.application = application
        self.store = application.store
        self._closed = False
        self._closing = False
        self._close_lock = threading.Lock()
        if (isinstance(request_drain_timeout_seconds, bool)
                or not isinstance(request_drain_timeout_seconds, (int, float))
                or not math.isfinite(request_drain_timeout_seconds)
                or request_drain_timeout_seconds <= 0):
            raise ValueError("request_drain_timeout_seconds must be a positive number.")
        self._request_drain_timeout_seconds = float(request_drain_timeout_seconds)
        self._request_condition = threading.Condition()
        self._active_http_requests = 0
        self._request_drain_error = None
        self.incident_scheduler_deployment = incident_scheduler_deployment
        if task_plan_recovery_service is not None:
            if task_execution_runtime is None:
                raise ValueError("task-plan recovery requires the configured task execution runtime.")
            if task_plan_recovery_service._store is not task_execution_runtime.task_store:
                raise ValueError("task-plan recovery must use the task execution runtime's exact task store.")
        self.task_execution_runtime = task_execution_runtime
        self.task_plan_recovery_service = task_plan_recovery_service
        self.task_worker_deployment = task_worker_deployment
        self._task_worker_shutdown_error = None
        self._incident_scheduler_shutdown_error = None
        self._startup_cleanup_error = None
        self._application_closed = False
        self._task_execution_closed = task_execution_runtime is None
        self._incident_scheduler_stopped = incident_scheduler_deployment is None
        if task_execution_runtime is not None:
            with task_execution_runtime._deployment_lock:
                existing_host = task_execution_runtime._host_runtime_owner
                if existing_host is not None:
                    raise ValueError("task_execution_runtime_already_has_api_host")
                task_execution_runtime._host_runtime_owner = self

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            with self._request_condition:
                admitted = not self._closing and not self._application_closed
                if admitted:
                    self._active_http_requests += 1
            if not admitted:
                body = b'{"error":"runtime_unavailable"}'
                await send({
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"cache-control", b"no-store"),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
            try:
                await self.web(scope, receive, send)
            finally:
                with self._request_condition:
                    self._active_http_requests -= 1
                    if self._active_http_requests == 0:
                        self._request_condition.notify_all()
            return
        if scope.get("type") != "lifespan":
            raise RuntimeError("ConversationRuntime supports HTTP and ASGI lifespan scopes.")
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                if self._closing or self._application_closed or self._closed:
                    await send({
                        "type": "lifespan.startup.failed",
                        "message": "runtime_unavailable",
                    })
                    return
                try:
                    self.application.refresh_approval_recovery()
                    if self.task_execution_runtime is not None:
                        self.task_execution_runtime.refresh_recovery()
                    if self.task_worker_deployment is not None:
                        self.task_worker_deployment.start()
                    if self.incident_scheduler_deployment is not None:
                        self.incident_scheduler_deployment.start()
                    # Operator recovery stays fenced until every startup
                    # reconciliation and supervised worker has initialized.
                    if self.task_plan_recovery_service is not None:
                        self.task_plan_recovery_service.set_available(True)
                    await send({"type": "lifespan.startup.complete"})
                except Exception:
                    try:
                        await asyncio.to_thread(self.close)
                    except Exception as cleanup_error:
                        # Keep a sanitized, observable signal that startup
                        # cleanup remains retryable on this runtime handle.
                        self._startup_cleanup_error = type(cleanup_error).__name__
                    else:
                        self._startup_cleanup_error = None
                    await send({"type": "lifespan.startup.failed", "message": "runtime_startup_failed"})
                    return
            elif message["type"] == "lifespan.shutdown":
                try:
                    await asyncio.to_thread(self.close)
                except Exception:
                    await send({
                        "type": "lifespan.shutdown.failed",
                        "message": "runtime_shutdown_failed",
                    })
                    return
                if not self._closed:
                    await send({
                        "type": "lifespan.shutdown.failed",
                        "message": "runtime_shutdown_incomplete",
                    })
                else:
                    await send({"type": "lifespan.shutdown.complete"})
                return

    @property
    def health(self) -> dict:
        """Expose host scheduler liveness without leaking worker task data."""
        scheduler = (
            self.incident_scheduler_deployment.health()
            if self.incident_scheduler_deployment is not None else {"status": "not_configured"}
        )
        return {
            "status": "degraded" if (
                self._incident_scheduler_shutdown_error or self._task_worker_shutdown_error
                or self._startup_cleanup_error
                or self._request_drain_error
                or self._active_http_request_count() > 0
                or self.application.recovery_candidates
                or (self.task_worker_deployment is not None
                    and self.task_worker_deployment.health["status"] != "ready")
                or (self.task_execution_runtime is not None
                    and self.task_execution_runtime.health["recovery"]["status"] == "review_required")
            ) else "ready",
            "incident_scheduler": scheduler,
            "task_worker": (
                self.task_worker_deployment.health
                if self.task_worker_deployment is not None else {"status": "not_configured"}
            ),
            "task_execution": (
                self.task_execution_runtime.health
                if self.task_execution_runtime is not None else {"status": "not_configured"}
            ),
            "approval_recovery": {
                "status": "review_required" if self.application.recovery_candidates else "clear",
                "candidate_count": len(self.application.recovery_candidates),
            },
            "shutdown_error": self._incident_scheduler_shutdown_error,
            "task_worker_shutdown_error": self._task_worker_shutdown_error,
            "startup_cleanup_error": self._startup_cleanup_error,
            "active_http_requests": self._active_http_request_count(),
            "request_drain_error": self._request_drain_error,
        }

    def _active_http_request_count(self) -> int:
        with self._request_condition:
            return self._active_http_requests

    def close(self) -> None:
        """Serialize shutdown; timed-out shutdown remains safe to retry."""
        with self._close_lock:
            self._close_locked()

    def _close_locked(self) -> None:
        """Stop owned resources once, retaining retry state after timeouts."""
        if self._closed:
            return
        with self._request_condition:
            self._closing = True
            drained = self._request_condition.wait_for(
                lambda: self._active_http_requests == 0,
                timeout=self._request_drain_timeout_seconds,
            )
            if not drained:
                self._request_drain_error = "http_request_drain_timeout"
                raise RuntimeError("API runtime shutdown timed out draining active HTTP requests.")
            self._request_drain_error = None
        if self.task_plan_recovery_service is not None:
            self.task_plan_recovery_service.set_available(False)

        task_worker_stopped = True
        try:
            if self.task_worker_deployment is not None:
                task_worker_stopped = self.task_worker_deployment.stop()
                if task_worker_stopped:
                    self._task_worker_shutdown_error = None
                else:
                    self._task_worker_shutdown_error = "task_worker_shutdown_timeout"
        except Exception:
            task_worker_stopped = False
            self._task_worker_shutdown_error = "task_worker_shutdown_failed"

        try:
            if self.incident_scheduler_deployment is not None:
                self.incident_scheduler_deployment.stop()
                scheduler_health = self.incident_scheduler_deployment.health()
                self._incident_scheduler_stopped = scheduler_health.get("status") == "stopped"
                self._incident_scheduler_shutdown_error = (
                    None if self._incident_scheduler_stopped
                    else "incident_scheduler_shutdown_timeout"
                )
        except Exception:
            self._incident_scheduler_stopped = False
            self._incident_scheduler_shutdown_error = "incident_scheduler_shutdown_failed"

        # The task runtime may still be serving an in-flight worker poll after
        # a bounded stop timeout. Keep it open and retry on a later close call.
        if task_worker_stopped and not self._task_execution_closed:
            self.task_execution_runtime.close(owner=self)
            self._task_execution_closed = True

        # The application runtime may own provider, owner-loop, and shared
        # persistence resources used by both task workers and the incident
        # scheduler. Neither consumer may outlive the application resources.
        # A failed scheduler stop is retryable and must defer application close.
        dependents_stopped = task_worker_stopped and self._incident_scheduler_stopped
        if dependents_stopped and not self._application_closed:
            self.application.close()
            self._application_closed = True

        self._closed = (
            self._application_closed
            and self._task_execution_closed
            and self._incident_scheduler_stopped
            and task_worker_stopped
        )
        if self._closed:
            self._startup_cleanup_error = None


def build_conversation_runtime(
    config: dict[str, Any],
    *,
    auth_service: BuiltInAuthService,
    agent_loop: AgentExecutionLoop,
    agent_loop_for_owner: Callable[[str], AgentExecutionLoop] | None = None,
    token_usage_tracker_for_owner: Callable[[str], TokenUsageTracker] | None = None,
    memory_for_owner: Callable[[str], Any] | None = None,
    owner_loop_lifecycle: Any | None = None,
    owns_memory_provider: bool = True,
    owns_semantic_verifier: bool = True,
    provider_resource: Any | None = None,
    owns_provider_resource: bool = False,
    owns_owner_loop_lifecycle: bool = True,
    memory_embedding_provider: Any | None = None,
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
    recurring_jobs: RecurringJobStore | None = None,
    workflow_runs: WorkflowRunStore | None = None,
    coding_execution_store: CodingTaskExecutionStore | None = None,
    coding_task_store: CodingTaskStore | None = None,
    agent_coordinator: SpecialistAgentCoordinator | None = None,
    agent_health_store: AgentHealthStore | None = None,
    provider_health_store: ProviderHealthStore | None = None,
    proactive_alert_store: ProactiveAlertStore | None = None,
    notification_preference_store: NotificationPreferenceStore | None = None,
    specialist_incident_subscription_store: SpecialistIncidentSubscriptionStore | None = None,
    agent_manifest_store: AgentManifestStore | None = None,
    agent_activation_registry: AgentActivationRegistry | None = None,
    worker_fleet: SpecialistWorkerFleet | None = None,
    worker_fleet_audit_store: WorkerFleetAuditStore | None = None,
    specialist_tool_audit_store: SpecialistToolAuditStore | None = None,
    incident_scheduler_deployment: SpecialistIncidentSchedulerDeployment | None = None,
    reconciliation_checkpoint_signing_key: bytes | None = None,
    reconciliation_checkpoint_key_id: str | None = None,
    checkpoint_archiver: NotificationReconciliationCheckpointArchiver | None = None,
    recovery_rehearsal_verifier: RecoveryRehearsalEvidenceVerifier | None = None,
    recovery_rehearsal_producer: RecoveryRehearsalEvidenceProducer | None = None,
    recovery_archive_retention_monitor: RecoveryArchiveRetentionMonitor | None = None,
    approval_recovery_scanner: ApprovalRecoveryScanner | None = None,
    tool_execution_ledger: SQLiteToolExecutionLedger | None = None,
    task_tool_recovery_service: TaskToolRecoveryService | None = None,
    conversation_tool_recovery_service: ConversationToolRecoveryService | None = None,
    task_execution_runtime: TaskExecutionRuntime | None = None,
    task_worker_deployment: TaskWorkerDeployment | None = None,
    task_plan_recovery_authorize: Callable[..., bool] | None = None,
    task_plan_recovery_verify_outcome: Callable[..., Any] | None = None,
    executive_planner: ExecutivePlanner | None = None,
    task_plan_submission_authorize: Callable[[Any, str, str], bool] | None = None,
    semantic_verifier: Callable[..., Any] | None = None,
    sandbox_docker_delivery_database_path: str | None = None,
) -> ConversationRuntime:
    """Build authenticated APIs around the shared conversation application core.

    Provider/auth construction belongs to the caller. API owner identity is
    always derived by the authenticated API from its session, never from config.

    ``agent_loop_for_owner`` remains a host-owned factory: returned loops are
    never individually closed by this builder. If the host transfers lifecycle
    ownership, ``owner_loop_lifecycle`` must coordinate shutdown of every loop
    it creates before the shared provider is closed. Provider ownership is
    transferred separately through ``provider_resource`` and its ownership flag.
    """
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService.")
    for name, value in (
        ("owns_memory_provider", owns_memory_provider),
        ("owns_semantic_verifier", owns_semantic_verifier),
        ("owns_provider_resource", owns_provider_resource),
        ("owns_owner_loop_lifecycle", owns_owner_loop_lifecycle),
    ):
        if type(value) is not bool:
            raise TypeError(f"{name} must be a boolean.")
    if not isinstance(agent_loop, AgentExecutionLoop):
        raise TypeError("agent_loop must be an AgentExecutionLoop.")
    if token_usage_tracker_for_owner is not None:
        if not callable(token_usage_tracker_for_owner):
            raise TypeError("token_usage_tracker_for_owner must be callable.")
        if agent_loop_for_owner is None:
            raise ValueError("owner-scoped token usage requires agent_loop_for_owner.")
    if tool_execution_ledger is None and config.get("tool_execution_ledger_path"):
        tool_execution_ledger = SQLiteToolExecutionLedger(
            str(config["tool_execution_ledger_path"])
        )
    if tool_execution_ledger is not None and not isinstance(
        tool_execution_ledger, SQLiteToolExecutionLedger
    ):
        raise TypeError("tool_execution_ledger must be a SQLiteToolExecutionLedger.")

    mcp_provider_receipt_store = None
    if config.get("mcp_provider_receipt_store_path"):
        mcp_provider_receipt_store = SQLiteMCPProviderReceiptStore(
            str(config["mcp_provider_receipt_store_path"])
        )
    if mcp_provider_receipt_store is not None and mcp_runtime is None:
        raise ValueError("MCP receipt evidence store requires an MCP runtime")
    if approval_recovery_scanner is not None and not isinstance(
        approval_recovery_scanner, ApprovalRecoveryScanner
    ):
        raise TypeError("approval_recovery_scanner must be an ApprovalRecoveryScanner.")
    if task_tool_recovery_service is not None and not isinstance(
        task_tool_recovery_service, TaskToolRecoveryService
    ):
        raise TypeError("task_tool_recovery_service must be a TaskToolRecoveryService.")
    if conversation_tool_recovery_service is not None and not isinstance(
        conversation_tool_recovery_service, ConversationToolRecoveryService
    ):
        raise TypeError("conversation_tool_recovery_service must be a ConversationToolRecoveryService.")
    if conversation_tool_recovery_service is not None:
        if tool_execution_ledger is None or conversation_tool_recovery_service._ledger is not tool_execution_ledger:
            raise ValueError("conversation recovery must share the configured execution ledger.")
    if task_execution_runtime is not None and not isinstance(
        task_execution_runtime, TaskExecutionRuntime
    ):
        raise TypeError("task_execution_runtime must be a TaskExecutionRuntime.")
    if task_worker_deployment is not None and not isinstance(
        task_worker_deployment, TaskWorkerDeployment
    ):
        raise TypeError("task_worker_deployment must be a TaskWorkerDeployment.")
    if task_worker_deployment is not None and (
        task_execution_runtime is None
        or task_worker_deployment.runtime is not task_execution_runtime
    ):
        raise ValueError("task worker deployment must use the exact configured task runtime.")
    if executive_planner is not None and not isinstance(executive_planner, ExecutivePlanner):
        raise TypeError("executive_planner must be an ExecutivePlanner.")
    if task_plan_submission_authorize is not None and not callable(task_plan_submission_authorize):
        raise TypeError("task_plan_submission_authorize must be callable.")
    if (executive_planner is None) != (task_plan_submission_authorize is None):
        raise ValueError("executive planner and submission authorization must be configured together.")
    if executive_planner is not None and task_execution_runtime is None:
        raise ValueError("executive task API requires task_execution_runtime.")
    if task_execution_runtime is not None and task_tool_recovery_service is not None:
        raise ValueError("provide task_execution_runtime or task_tool_recovery_service, not both.")
    if (task_plan_recovery_authorize is None) != (task_plan_recovery_verify_outcome is None):
        raise ValueError("task-plan recovery authorization and evidence verifier must be configured together")
    if task_plan_recovery_authorize is not None and (
        not callable(task_plan_recovery_authorize) or not callable(task_plan_recovery_verify_outcome)
    ):
        raise TypeError("task-plan recovery adapters must be callable")
    if task_plan_recovery_authorize is not None and task_execution_runtime is None:
        raise ValueError("task-plan recovery adapters require task_execution_runtime")
    if task_execution_runtime is not None:
        # Conversation dispatch, task dispatch, and operator recovery must
        # observe the same durable execution ledger. Never compose two
        # independent ledgers under one API surface.
        if tool_execution_ledger is None:
            tool_execution_ledger = task_execution_runtime.execution_ledger
        elif tool_execution_ledger is not task_execution_runtime.execution_ledger:
            raise ValueError(
                "task execution runtime and conversation runtime must share one execution ledger."
            )
        task_tool_recovery_service = task_execution_runtime.recovery
    if task_tool_recovery_service is not None and tool_execution_ledger is not None:
        if task_tool_recovery_service._ledger is not tool_execution_ledger:
            raise ValueError(
                "task tool recovery service must use the configured execution ledger."
            )
    if approval_recovery_scanner is not None and tool_execution_ledger is not None:
        approval_recovery_scanner.attach_execution_ledger(tool_execution_ledger)

    # An approval-enabled primary loop must always have a recovery authority.
    # Construct it from the exact audit store used by the service when the host
    # has not supplied one; never leave durable approvals without restart scans.
    primary_approval_service = agent_loop.approval_service
    if primary_approval_service is not None:
        if not isinstance(primary_approval_service, StructuredToolApprovalService):
            raise TypeError("agent loop approval_service must be a StructuredToolApprovalService.")
        if tool_execution_ledger is None:
            raise ValueError(
                "approval-enabled agent loops require tool_execution_ledger or tool_execution_ledger_path."
            )
        if approval_recovery_scanner is None:
            approval_recovery_scanner = ApprovalRecoveryScanner(
                primary_approval_service.audit_log, tool_execution_ledger
            )

    def wire_execution_ledger(loop: AgentExecutionLoop) -> AgentExecutionLoop:
        if not isinstance(loop, AgentExecutionLoop):
            raise TypeError("owner loop resolver must return an AgentExecutionLoop.")
        service = loop.approval_service
        if service is None:
            return loop
        if not isinstance(service, StructuredToolApprovalService):
            raise TypeError("agent loop approval_service must be a StructuredToolApprovalService.")
        if tool_execution_ledger is None:
            raise ValueError(
                "approval-enabled agent loops require tool_execution_ledger or tool_execution_ledger_path."
            )
        if approval_recovery_scanner is None:
            raise ValueError(
                "approval-enabled owner loops require a shared approval recovery scanner."
            )
        if service.audit_log is not approval_recovery_scanner.audit_log:
            raise ValueError(
                "approval recovery scanner and approval service must share the same audit log instance."
            )
        if service.execution_ledger not in (None, tool_execution_ledger):
            raise ValueError("approval service is already bound to a different execution ledger.")
        service.execution_ledger = tool_execution_ledger
        return loop

    if agent_loop_for_owner is not None:
        if not callable(agent_loop_for_owner):
            raise TypeError("agent_loop_for_owner must be callable.")
        owner_loop_resolver = agent_loop_for_owner
        usage_lock = threading.RLock()
        owner_usage_trackers: dict[str, TokenUsageTracker] = {}
        owner_loop_scopes = weakref.WeakKeyDictionary()
        owner_usage_paths: dict[str, str] = {}
        owner_usage_tracker_owners = weakref.WeakKeyDictionary()

        def resolve_owner_loop(owner_id: str) -> AgentExecutionLoop:
            # Resolve and validate before mutating caller-owned loop bindings or
            # publishing owner/tracker registrations into the shared caches.
            # The resolver retains loop ownership unless the host has separately
            # registered those instances with its owner_loop_lifecycle.
            loop = owner_loop_resolver(owner_id)
            if not isinstance(loop, AgentExecutionLoop):
                raise TypeError("owner loop resolver must return an AgentExecutionLoop.")
            if token_usage_tracker_for_owner is None:
                return wire_execution_ledger(loop)

            with usage_lock:
                prior_owner = owner_loop_scopes.get(loop)
                if prior_owner is not None and prior_owner != owner_id:
                    raise ValueError("owner loop instances must not be shared across token-usage scopes.")

                tracker = owner_usage_trackers.get(owner_id)
                new_tracker = tracker is None
                if new_tracker:
                    tracker = token_usage_tracker_for_owner(owner_id)
                    if not isinstance(tracker, TokenUsageTracker):
                        raise TypeError("owner usage tracker factory must return TokenUsageTracker.")
                    prior_tracker_owner = owner_usage_tracker_owners.get(tracker)
                    if prior_tracker_owner is not None and prior_tracker_owner != owner_id:
                        raise ValueError("token usage tracker instances must not be shared across owners.")
                    if tracker.path is not None:
                        path_key = str(tracker.path)
                        prior_path_owner = owner_usage_paths.get(path_key)
                        if prior_path_owner is not None and prior_path_owner != owner_id:
                            raise ValueError("persistent token usage paths must be unique per owner.")
                else:
                    path_key = str(tracker.path) if tracker.path is not None else None

                adapter = loop.model
                if not isinstance(adapter, ProviderAgentAdapter):
                    raise TypeError("owner-scoped usage requires ProviderAgentAdapter model instances.")
                if (loop.stream_model is not None
                        and getattr(loop.stream_model, "__self__", None) is not adapter):
                    raise TypeError("owner-scoped usage requires the provider adapter's streaming path.")

                approval_service = loop.approval_service
                prior_ledger = (
                    approval_service.execution_ledger
                    if approval_service is not None else None
                )
                prior_usage_tracker = adapter.usage_tracker
                try:
                    wire_execution_ledger(loop)
                    adapter.set_usage_tracker(tracker)
                except Exception as binding_error:
                    cleanup_errors = []
                    if approval_service is not None:
                        try:
                            approval_service.execution_ledger = prior_ledger
                        except Exception as exc:
                            cleanup_errors.append(exc)
                    try:
                        adapter.set_usage_tracker(prior_usage_tracker)
                    except Exception as exc:
                        cleanup_errors.append(exc)
                    if cleanup_errors:
                        binding_error.yuki_cleanup_failures = tuple(cleanup_errors)
                    raise

                # Publish cache entries only after every validation and binding
                # step succeeds; failed attempts cannot poison future resolutions.
                owner_loop_scopes[loop] = owner_id
                if new_tracker:
                    if tracker.path is not None:
                        owner_usage_paths[path_key] = owner_id
                    owner_usage_tracker_owners[tracker] = owner_id
                    owner_usage_trackers[owner_id] = tracker
            return loop

        agent_loop_for_owner = resolve_owner_loop
    if memory_for_owner is not None and not callable(memory_for_owner):
        raise TypeError("memory_for_owner must be callable.")
    if memory_for_owner is None and config.get("memory_enabled", False):
        memory_for_owner = OwnerMemoryFactory(
            config,
            embedding_provider=memory_embedding_provider,
        )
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
    if recurring_jobs is not None and not isinstance(recurring_jobs, RecurringJobStore):
        raise TypeError("recurring_jobs must be a RecurringJobStore")
    if workflow_runs is not None and not isinstance(workflow_runs, WorkflowRunStore):
        raise TypeError("workflow_runs must be a WorkflowRunStore")
    if coding_execution_store is not None and not isinstance(coding_execution_store, CodingTaskExecutionStore):
        raise TypeError("coding_execution_store must be a CodingTaskExecutionStore")
    if coding_task_store is not None and not isinstance(coding_task_store, CodingTaskStore):
        raise TypeError("coding_task_store must be a CodingTaskStore")
    if agent_coordinator is not None and not isinstance(agent_coordinator, SpecialistAgentCoordinator):
        raise TypeError("agent_coordinator must be a SpecialistAgentCoordinator")
    if agent_health_store is not None and not isinstance(agent_health_store, AgentHealthStore):
        raise TypeError("agent_health_store must be an AgentHealthStore")
    if provider_health_store is not None and not isinstance(provider_health_store, ProviderHealthStore):
        raise TypeError("provider_health_store must be a ProviderHealthStore")
    if proactive_alert_store is not None and not isinstance(proactive_alert_store, ProactiveAlertStore):
        raise TypeError("proactive_alert_store must be a ProactiveAlertStore")
    if reconciliation_checkpoint_signing_key is not None and (
        not isinstance(reconciliation_checkpoint_signing_key, bytes)
        or len(reconciliation_checkpoint_signing_key) < 32
    ):
        raise ValueError("reconciliation_checkpoint_signing_key must contain at least 32 bytes")
    if (reconciliation_checkpoint_signing_key is None) != (reconciliation_checkpoint_key_id is None):
        raise ValueError("reconciliation checkpoint signing key and key ID must be configured together")
    if notification_preference_store is not None and not isinstance(notification_preference_store, NotificationPreferenceStore):
        raise TypeError("notification_preference_store must be a NotificationPreferenceStore")
    if (specialist_incident_subscription_store is not None
            and not isinstance(specialist_incident_subscription_store, SpecialistIncidentSubscriptionStore)):
        raise TypeError("specialist_incident_subscription_store must be a SpecialistIncidentSubscriptionStore")
    if specialist_incident_subscription_store is not None and agent_manifest_store is None:
        raise ValueError("incident subscriptions require agent_manifest_store")
    if agent_manifest_store is not None and not isinstance(agent_manifest_store, AgentManifestStore):
        raise TypeError("agent_manifest_store must be an AgentManifestStore")
    if agent_activation_registry is not None and not isinstance(agent_activation_registry, AgentActivationRegistry):
        raise TypeError("agent_activation_registry must be an AgentActivationRegistry")
    if worker_fleet is not None and not isinstance(worker_fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet must be a SpecialistWorkerFleet")
    if worker_fleet_audit_store is not None and not isinstance(worker_fleet_audit_store, WorkerFleetAuditStore):
        raise TypeError("worker_fleet_audit_store must be a WorkerFleetAuditStore")
    if (worker_fleet is None) != (worker_fleet_audit_store is None):
        raise ValueError("worker_fleet and worker_fleet_audit_store must be configured together")
    if sandbox_docker_delivery_database_path is not None and (
        not isinstance(sandbox_docker_delivery_database_path, str)
        or not sandbox_docker_delivery_database_path.strip()
    ):
        raise ValueError("sandbox_docker_delivery_database_path must be a non-empty path")
    if specialist_tool_audit_store is not None and not isinstance(specialist_tool_audit_store, SpecialistToolAuditStore):
        raise TypeError("specialist_tool_audit_store must be a SpecialistToolAuditStore")
    if incident_scheduler_deployment is not None and not isinstance(incident_scheduler_deployment, SpecialistIncidentSchedulerDeployment):
        raise TypeError("incident_scheduler_deployment must be a SpecialistIncidentSchedulerDeployment")
    if incident_scheduler_deployment is not None and specialist_tool_audit_store is None:
        raise ValueError("incident scheduler deployment requires specialist_tool_audit_store")
    if incident_scheduler_deployment is not None and incident_scheduler_deployment.worker.store is not specialist_tool_audit_store:
        raise ValueError("incident scheduler must use the configured specialist audit store")
    if provider_health_store is not None and agent_coordinator is None:
        raise ValueError("provider health API requires an agent coordinator")
    if proactive_alert_store is not None and provider_health_store is None:
        raise ValueError("provider alert API requires a provider health store")
    if agent_health_store is not None and agent_coordinator is None:
        raise ValueError("agent health API requires an agent coordinator")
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

    task_plan_recovery_service = (
        TaskPlanRecoveryService(
            task_store=task_execution_runtime.task_store,
            authorize=task_plan_recovery_authorize,
            verify_outcome=task_plan_recovery_verify_outcome,
            available=False,
        )
        if task_execution_runtime is not None and task_plan_recovery_authorize is not None
        else None
    )

    task_result_context_for_owner = (
        (lambda owner_id: TaskResultContextProvider(
            task_execution_runtime.task_store, owner_id=owner_id,
        ))
        if task_execution_runtime is not None else None
    )
    # Snapshot caller-owned MCP bindings before mutating them. Composition
    # failures must restore the exact pre-call references, including scanner
    # and verifier internals, without closing caller-owned resources.
    mcp_binding_state = (
        mcp_runtime.begin_binding_transaction() if mcp_runtime is not None else None
    )
    # Defer caller-owned scanner/model mutations until the rollback boundary.
    # Their exact prior references are restored if any later API wiring fails.
    approval_scanner_prior_ledger = (
        approval_recovery_scanner.execution_ledger
        if approval_recovery_scanner is not None else None
    )
    primary_approval_service_prior_ledger = (
        primary_approval_service.execution_ledger
        if primary_approval_service is not None else None
    )
    application = None
    try:
        if approval_recovery_scanner is not None and tool_execution_ledger is not None:
            approval_recovery_scanner.attach_execution_ledger(tool_execution_ledger)
        wire_execution_ledger(agent_loop)
        if mcp_runtime is not None and tool_execution_ledger is not None:
            mcp_runtime.bind_execution_ledger(tool_execution_ledger)
        if mcp_runtime is not None and mcp_provider_receipt_store is not None:
            mcp_runtime.bind_provider_receipt_store(
                mcp_provider_receipt_store,
                key_references=config.get("mcp_provider_receipt_key_refs"),
            )
        mcp_recovery_scanner = (
            mcp_runtime.recovery_scanner if mcp_runtime is not None else None
        )
        if mcp_runtime is not None and tool_execution_ledger is not None:
            if mcp_recovery_scanner is None:
                raise ValueError("MCP runtime must expose its shared durable recovery scanner.")
            if mcp_recovery_scanner.execution_ledger is not tool_execution_ledger:
                raise ValueError("MCP recovery scanner must share the API execution ledger.")
        # Include shared application construction in the API composition
        # rollback boundary. The application builder performs its own
        # dependency cleanup, while this layer owns the returned handle.
        application = build_conversation_application_runtime(
            config, agent_loop=agent_loop, agent_loop_for_owner=agent_loop_for_owner,
            memory_for_owner=memory_for_owner,
            task_result_context_for_owner=task_result_context_for_owner,
            owner_loop_lifecycle=owner_loop_lifecycle,
            owns_memory_provider=owns_memory_provider,
            owns_semantic_verifier=owns_semantic_verifier,
            provider_resource=provider_resource,
            owns_provider_resource=owns_provider_resource,
            owns_owner_loop_lifecycle=owns_owner_loop_lifecycle,
            approval_recovery_scanner=approval_recovery_scanner,
            mcp_recovery_scanner=mcp_recovery_scanner,
            tool_execution_ledger=tool_execution_ledger,
            semantic_verifier=semantic_verifier,
        )
        if conversation_tool_recovery_service is None and config.get("conversation_tool_recovery_audit_path"):
            if tool_execution_ledger is None:
                raise ValueError(
                    "conversation recovery audit requires the shared tool execution ledger."
                )
            conversation_audit = SQLiteConversationToolRecoveryAuditLog(
                str(config["conversation_tool_recovery_audit_path"])
            )
            conversation_tool_recovery_service = ConversationToolRecoveryService(
                conversation_store=application.store,
                execution_ledger=tool_execution_ledger,
                audit_log=conversation_audit,
            )
        app = YukiConversationAPI(
            auth_service, application.conversations, tools_for_user=tools_for_user,
            provider_catalog=provider_catalog, provider_selector=provider_selector,
            semantic_verification_audit=getattr(
                application.conversations, "semantic_verification_audit", None,
            ),
        )
        if executive_planner is not None:
            app = AuthenticatedAgentTaskAPI(
                app, auth_service, task_execution_runtime, executive_planner,
                task_plan_submission_authorize,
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
            if mcp_recovery_scanner is not None:
                app = AuthenticatedMCPRecoveryAPI(
                    app, auth_service, mcp_recovery_scanner,
                    receipt_store=mcp_provider_receipt_store,
                )
        if recurring_jobs is not None:
            app = AuthenticatedRecurringAutomationAPI(app, auth_service, recurring_jobs)
        if workflow_runs is not None:
            app = AuthenticatedWorkflowAPI(app, auth_service, workflow_runs, specialist_tool_audit_store)
        if coding_execution_store is not None:
            app = AuthenticatedCodingExecutionAPI(app, auth_service, coding_execution_store)
            app = AuthenticatedCodingExecutionHistoryAPI(app, auth_service, coding_execution_store)
        if coding_task_store is not None:
            app = AuthenticatedCodingTaskAPI(app, auth_service, coding_task_store)
        if agent_coordinator is not None:
            app = AuthenticatedAgentRegistryAPI(
                app, auth_service, agent_coordinator, health_store=agent_health_store,
                provider_health_store=provider_health_store,
                proactive_alert_store=proactive_alert_store,
                notification_preference_store=notification_preference_store,
                agent_manifest_store=agent_manifest_store,
                agent_activation_registry=agent_activation_registry,
                specialist_incident_subscription_store=specialist_incident_subscription_store,
            )
        if worker_fleet is not None:
            app = AuthenticatedWorkerFleetAPI(app, auth_service, worker_fleet, worker_fleet_audit_store)
        if recovery_rehearsal_producer is not None and not isinstance(
            recovery_rehearsal_producer, RecoveryRehearsalEvidenceProducer,
        ):
            raise TypeError("recovery_rehearsal_producer must be a RecoveryRehearsalEvidenceProducer")
        if recovery_rehearsal_verifier is not None and not isinstance(
            recovery_rehearsal_verifier, RecoveryRehearsalEvidenceVerifier,
        ):
            raise TypeError("recovery_rehearsal_verifier must be a RecoveryRehearsalEvidenceVerifier")
        if recovery_archive_retention_monitor is not None and not isinstance(
            recovery_archive_retention_monitor, RecoveryArchiveRetentionMonitor,
        ):
            raise TypeError("recovery_archive_retention_monitor must be a RecoveryArchiveRetentionMonitor")
        if memory_for_owner is not None and specialist_tool_audit_store is not None:
            app = AuthenticatedMemoryManagementAPI(app, auth_service, memory_for_owner, specialist_tool_audit_store)
        if sandbox_docker_delivery_database_path is not None:
            app = AuthenticatedDockerDeliveryReconciliationAPI(
                app, auth_service, database_path=sandbox_docker_delivery_database_path,
            )
        if specialist_tool_audit_store is not None:
            app = AuthenticatedSpecialistToolAuditAPI(
                app, auth_service, specialist_tool_audit_store, proactive_alert_store,
                reconciliation_checkpoint_signing_key=reconciliation_checkpoint_signing_key,
                reconciliation_checkpoint_key_id=reconciliation_checkpoint_key_id,
                checkpoint_archiver=checkpoint_archiver,
                recovery_rehearsal_verifier=recovery_rehearsal_verifier,
                recovery_rehearsal_producer=recovery_rehearsal_producer,
                recovery_archive_retention_monitor=recovery_archive_retention_monitor,
            )
        if approval_recovery_scanner is not None:
            app = AuthenticatedApprovalRecoveryAPI(app, auth_service, approval_recovery_scanner)
        if task_tool_recovery_service is not None:
            app = AuthenticatedTaskToolRecoveryAPI(app, auth_service, task_tool_recovery_service)
        if conversation_tool_recovery_service is not None:
            if conversation_tool_recovery_service._store is not application.store:
                raise ValueError("conversation recovery must use the exact configured conversation store.")
            app = AuthenticatedConversationToolRecoveryAPI(
                app, auth_service, conversation_tool_recovery_service,
            )
        runtime = ConversationRuntime(
            app, application, incident_scheduler_deployment,
            task_execution_runtime=task_execution_runtime,
            task_plan_recovery_service=task_plan_recovery_service,
            task_worker_deployment=task_worker_deployment,
            request_drain_timeout_seconds=config.get("api_request_drain_timeout_seconds", 30.0),
        )
        if mcp_runtime is not None:
            mcp_runtime.commit_binding_transaction()
        return runtime
    except Exception as composition_error:
        # Preserve the original wiring failure and retain the application handle
        # if cleanup fails, allowing the outer host to retry during shutdown.
        if application is not None:
            try:
                application.close()
            except Exception:
                existing = tuple(getattr(composition_error, "yuki_cleanup_failures", ()))
                composition_error.yuki_cleanup_failures = existing + (application,)
        if approval_recovery_scanner is not None:
            try:
                with approval_recovery_scanner._binding_lock:
                    approval_recovery_scanner._execution_ledger = approval_scanner_prior_ledger
            except Exception as rollback_error:
                existing = tuple(getattr(composition_error, "yuki_cleanup_failures", ()))
                composition_error.yuki_cleanup_failures = existing + (rollback_error,)
        if primary_approval_service is not None:
            try:
                primary_approval_service.execution_ledger = primary_approval_service_prior_ledger
            except Exception as rollback_error:
                existing = tuple(getattr(composition_error, "yuki_cleanup_failures", ()))
                composition_error.yuki_cleanup_failures = existing + (rollback_error,)
        if mcp_runtime is not None and mcp_binding_state is not None:
            try:
                mcp_runtime.rollback_binding_transaction(mcp_binding_state)
            except Exception as rollback_error:
                existing = tuple(getattr(composition_error, "yuki_cleanup_failures", ()))
                composition_error.yuki_cleanup_failures = existing + (rollback_error,)
        raise
