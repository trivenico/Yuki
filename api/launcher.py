"""Launch the authenticated Yuki web/API runtime with owned resources.

The launcher is intentionally loopback-only. Public deployment remains disabled
until a separately reviewed reverse-proxy, trusted-host and rate-limit entrypoint
is available.
"""
from __future__ import annotations

import os
import hashlib
from pathlib import Path

from api.runtime import build_conversation_runtime
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.config import load_config
from core.portable_paths import desktop_data_root, workspace_path, ensure_private_directory
from ui.desktop.storage import prepare_private_desktop_root
from core.guarded_tool_runtime import GuardedToolRuntime
from core.device_pairing import DevicePairingService
from core.device_agent import DeviceAgentService
from core.device_resource_reservations import DeviceResourceReservationService
from core.income_opportunities import SQLiteIncomeOpportunityStore
from evaluation.inference_metrics import InferenceMetricsStore
from core.inference_runtime import build_inference_job_service
from core.structured_tool_protocol import StructuredToolProtocol
from core.resource_lifecycle import ResourceLifecycle
from core.proactive_preferences import ProactiveNotificationPreferences
from core.proactive_alerts import ProactiveAlertStore
from core.skill_improvement_proposals import SkillImprovementProposalStore
from core.skill_artifact_store import ImmutableSkillArtifactStore
from core.skill_proposal_evidence import SkillProposalEvidenceVerifier
from core.skill_proposal_promotion_gate import SkillProposalPromotionGate
from core.authorized_skill_proposals import AuthorizedSkillProposalService
from learning.service import OwnerLearningService
from automation.specialist_tool_audit import SpecialistToolAuditStore
from automation.task_runtime import TaskRuntime
from automation.recurring_automation_store import RecurringAutomationStore
from automation.workflow_store import WorkflowRunStore
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from companion.memory import MemoryConsentStore
from companion.secure_memory import EncryptedMemoryStore
from core.owner_memory_service import OwnerMemoryService
from core.owner_erasure_fence import OwnerErasureFence
from providers.agent_adapter import ProviderAgentAdapter
from providers.factory import create_provider
from providers.runtime_manager import ProviderRuntimeManager


class DenyAllTools:
    """No tools are exposed by the initial web deployment profile."""

    @staticmethod
    def authorize_tool(name: str) -> bool:
        return False


def create_app():
    config = load_config()
    workspace = prepare_private_desktop_root(workspace_path(str(config["workspace"])))
    profile_root = prepare_private_desktop_root(desktop_data_root())

    # CLI bootstrap, native desktop login and the web surface must resolve the
    # same authenticated owner database; conversation data stays in workspace.
    auth = BuiltInAuthService(str(profile_root / "auth.sqlite3"))
    try:
        bootstrap_username = os.environ.get("YUKI_BOOTSTRAP_ADMIN_USERNAME", "").strip()
        bootstrap_password = os.environ.get("YUKI_BOOTSTRAP_ADMIN_PASSWORD", "")
        if bootstrap_username or bootstrap_password:
            if not bootstrap_username or not bootstrap_password:
                raise RuntimeError(
                    "Set both YUKI_BOOTSTRAP_ADMIN_USERNAME and YUKI_BOOTSTRAP_ADMIN_PASSWORD."
                )
            try:
                auth.bootstrap_admin(bootstrap_username, bootstrap_password)
            except PermissionError as exc:
                if str(exc) != "Initial administrator already exists.":
                    raise
    except BaseException:
        try:
            ResourceLifecycle((auth,), stop_on_error=True).close()
        except Exception as cleanup_error:
            raise RuntimeError(
                "Web startup failed and authentication resources could not be closed safely."
            ) from cleanup_error
        raise

    try:
        provider = create_provider(config)
    except BaseException as startup_error:
        try:
            ResourceLifecycle((auth,), stop_on_error=True).close()
        except Exception as cleanup_error:
            raise RuntimeError(
                "Web startup failed and authentication resources could not be closed safely."
            ) from cleanup_error
        raise
    try:
        adapter = ProviderAgentAdapter(provider)
        provider_manager = ProviderRuntimeManager(
            config, adapter, workspace / "provider-selection.json", environ=os.environ,
        )
    except Exception:
        try:
            ResourceLifecycle((auth, provider), stop_on_error=True).close()
        except Exception as cleanup_error:
            raise RuntimeError(
                "Web startup failed and the initial provider could not be closed safely."
            ) from cleanup_error
        raise

    # Track every constructed service for deterministic startup rollback and shutdown.
    startup_resources = [auth, provider, provider_manager]
    ownership_transferred = False
    try:
        protocol = StructuredToolProtocol(GuardedToolRuntime({}, DenyAllTools()))
        agent_loop = AgentExecutionLoop(
            adapter,
            protocol,
            stream_model=adapter.stream_model,
            max_model_turns=8,
            max_tool_calls=1,
            max_duration_seconds=120,
        )
        inference_database = workspace / "inference.sqlite3"
        device_pairing = DevicePairingService(inference_database)
        startup_resources.append(device_pairing)
        resource_reservations = DeviceResourceReservationService(
            str(profile_root / "device-reservations.sqlite3"),
            auth, device_pairing,
        )
        startup_resources.append(resource_reservations)
        inference_jobs = build_inference_job_service(
            str(inference_database), device_pairing,
            reservation_service=resource_reservations,
        )
        startup_resources.append(inference_jobs)
        device_agent = DeviceAgentService(
            inference_database, device_pairing,
            reservation_service=resource_reservations,
            inference_job_service=inference_jobs,
        )
        startup_resources.append(device_agent)
        # Pending cross-database revocations must be repaired before reservation
        # expiry recovery or any authenticated worker/API traffic is accepted.
        revocation_recovery = device_agent.reconcile_device_revocations(limit=100)
        if revocation_recovery["deferred"]:
            raise RuntimeError("device_revocation_recovery_incomplete")
        # Resolve durable cancellation releases before expiry can terminalize
        # their reservations. The shared runtime repeats this check for callers
        # that compose the API without this standard launcher.
        release_recovery = inference_jobs.reconcile_pending_reservation_releases(
            resource_reservations, limit=1000,
        )
        if release_recovery["remaining"]:
            raise RuntimeError("inference_reservation_release_recovery_incomplete")
        resource_reservations.expire_stale_reservations(limit=1000)
        income_opportunities = SQLiteIncomeOpportunityStore(
            str(workspace / "income-opportunities.sqlite3")
        )
        startup_resources.append(income_opportunities)
        inference_metrics_store = InferenceMetricsStore(
            profile_root / "inference-metrics.sqlite3",
            authorize=lambda owner_id, action: (
                action == "inference_metrics:read" and auth.is_active_user(owner_id)
            ),
        )
        startup_resources.append(inference_metrics_store)
        # Conversation, memory and learning share one durable owner tombstone ledger.
        owner_erasure_fence = OwnerErasureFence(workspace / "owner-erasure.sqlite3")
        startup_resources.append(owner_erasure_fence)
        recurring_store = RecurringAutomationStore(
            profile_root / "recurring-automation.sqlite3",
            erasure_fence=owner_erasure_fence,
        )
        startup_resources.append(recurring_store)
        learning_service = OwnerLearningService(
            profile_root / "learning", erasure_fence=owner_erasure_fence,
        )
        startup_resources.append(learning_service)
        proactive_preferences = ProactiveNotificationPreferences(
            profile_root / "proactive-notification-preferences.sqlite3",
        )
        startup_resources.append(proactive_preferences)
        proactive_alerts = ProactiveAlertStore(
            profile_root / "proactive-alerts.sqlite3",
        )
        startup_resources.append(proactive_alerts)
        # Desktop and hosted surfaces share one durable owner-scoped task journal.
        # The hosted API permits owner-scoped submission and explicit approval,
        # but never starts workers or a scheduler; queued work remains inert.
        task_store = WorkflowRunStore(str(profile_root / "tasks.sqlite3"))
        startup_resources.append(task_store)
        task_runtime = TaskRuntime(
            task_store, authorize=auth.task_runtime_authorizer(),
            # Learning ownership comes only from the immutable owner recorded
            # in the durable task row, never from the worker/service actor.
            learning_service=learning_service,
            learning_owner_resolver=lambda run: run.owner_id,
            approval_session_validator=auth.is_session_hash_active,
            approval_execution_authorizer=auth.authorize_task_execution,
        )
        startup_resources.append(task_runtime)
        # Auth commits revocations to its own durable outbox before dispatch.
        # The task-side operation is idempotent; startup retries anything left
        # pending by a process crash or transient SQLite failure.
        auth.set_session_revocation_handler(
            task_runtime.revoke_session_approvals_by_hash,
        )
        session_revocation_recovery = auth.dispatch_pending_session_revocations(
            limit=1000,
        )
        if session_revocation_recovery["deferred"]:
            raise RuntimeError("session_revocation_recovery_incomplete")
        # Persistent audit evidence is host-owned and mounted behind the same
        # BuiltInAuthService as the rest of the authenticated API surface.
        specialist_tool_audit_store = SpecialistToolAuditStore(
            str(profile_root / "specialist-tool-audit.sqlite3"),
        )
        startup_resources.append(specialist_tool_audit_store)
        # Compose the authenticated activation registry from trusted,
        # host-defined specialist handlers. Manifests supply metadata and
        # requested authority only; they never supply executable code.
        specialist_control_plane = build_hosted_specialist_runtime(
            profile_root, provider_manager=provider_manager,
        )
        startup_resources.extend((
            specialist_control_plane.manifest_store,
            specialist_control_plane.provider_health_store,
            specialist_control_plane.activation_registry,
            specialist_control_plane.health_store,
            specialist_control_plane.coordinator,
            specialist_control_plane.task_runtime,
            specialist_control_plane.task_runtime.store,
        ))
        # The hosted task runtime deliberately denies task execution. Keep
        # reconciliation composed as an explicit maintenance capability, but
        # do not start a polling supervisor until a real owner-scoped task-event
        # producer is wired into this application runtime.
        memory_consent = MemoryConsentStore(profile_root / "memory-consent.json")
        startup_resources.append(memory_consent)
        # Capture the selected store implementation at composition time.
        # Runtime store creation may happen after test/host patch scopes end;
        # the composed owner-memory factory must remain stable for its lifetime.
        memory_store_type = EncryptedMemoryStore

        def encrypted_owner_memory_store(path: Path, owner_id: str):
            owner_key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
            return memory_store_type(
                path, keyring_account="owner-" + owner_key,
            )

        # Reuse the fence already composed with learning and ConversationStore.
        memory_service = OwnerMemoryService(
            profile_root / "memory", memory_consent,
            store_factory=encrypted_owner_memory_store,
            erasure_fence=owner_erasure_fence,
        )
        startup_resources.append(memory_service)
        # Candidate skill revisions remain inert: the proposal API stores metadata,
        # immutable bytes and evidence digests but never registers or executes code.
        skill_proposal_store = SkillImprovementProposalStore(profile_root / "skill-proposals.sqlite3")
        startup_resources.append(skill_proposal_store)
        skill_artifact_store = ImmutableSkillArtifactStore(
            ensure_private_directory(profile_root / "skill-artifacts")
        )
        startup_resources.append(skill_artifact_store)
        skill_evidence_root = ensure_private_directory(profile_root / "skill-evidence")
        skill_evidence_verifier = SkillProposalEvidenceVerifier(skill_evidence_root)
        startup_resources.append(skill_evidence_verifier)
        skill_promotion_gate = SkillProposalPromotionGate(
            skill_proposal_store, skill_evidence_verifier,
            artifact_store=skill_artifact_store,
        )
        startup_resources.append(skill_promotion_gate)
        skill_proposal_service = AuthorizedSkillProposalService(
            auth, skill_proposal_store, skill_promotion_gate,
        )
        startup_resources.append(skill_proposal_service)
        # The API runtime builder owns rollback once invoked: it closes the
        # supplied resources on validation, application-composition, and wrapper
        # construction failures. Mark transfer before the call to avoid closing
        # non-idempotent resources a second time in this launcher's exception path.
        ownership_transferred = True
        runtime = build_conversation_runtime(
            config, auth_service=auth, agent_loop=agent_loop,
            provider_catalog=provider_manager.catalog,
            provider_selector=provider_manager.select,
            device_pairing=device_pairing, inference_jobs=inference_jobs,
            device_agent=device_agent, reservation_service=resource_reservations,
            income_opportunities=income_opportunities,
            inference_metrics_store=inference_metrics_store,
            learning_service=learning_service,
            proactive_preferences=proactive_preferences,
            proactive_alerts=proactive_alerts,
            recurring_store=recurring_store,
            owner_erasure_fence=owner_erasure_fence,
            task_runtime=task_runtime,
            specialist_tool_audit_store=specialist_tool_audit_store,
            agent_coordinator=specialist_control_plane.coordinator,
            agent_manifest_store=specialist_control_plane.manifest_store,
            agent_health_store=specialist_control_plane.health_store,
            agent_activation_registry=specialist_control_plane.activation_registry,
            memory_service=memory_service,
            skill_proposal_service=skill_proposal_service,
            owned_resources=tuple(startup_resources),
        )
        return runtime
    except Exception:
        if not ownership_transferred:
            try:
                ResourceLifecycle(tuple(startup_resources), stop_on_error=True).close()
            except Exception as cleanup_error:
                raise RuntimeError(
                    "Web startup failed and owned resources could not be closed safely."
                ) from cleanup_error
        raise


def main():
    # Enforce the deployment boundary before importing optional server packages:
    # even a minimal install must reject public binding deterministically.
    host = os.environ.get("YUKI_WEB_HOST", "127.0.0.1").strip()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise SystemExit(
            "This launcher supports loopback binding only. Public deployment requires "
            "a separately reviewed reverse-proxy and rate-limited deployment entrypoint."
        )
    port_raw = os.environ.get("YUKI_WEB_PORT", "8000")
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise SystemExit("YUKI_WEB_PORT must be an integer.") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("YUKI_WEB_PORT must be between 1 and 65535.")
    try:
        import uvicorn
    except ImportError as exc:
        raise SystemExit(
            "Install the optional web extra: python -m pip install -e '.[web]'."
        ) from exc
    runtime = create_app()
    try:
        uvicorn.run(runtime, host=host, port=port, lifespan="on")
    finally:
        # Uvicorn normally sends ASGI lifespan shutdown; this fallback also
        # closes resources when bind/startup fails before lifespan is entered.
        runtime.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
