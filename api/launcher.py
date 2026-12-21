"""Canonical local web-server composition for Yuki.

The module is imported only for the explicit `yuki web` command. Importing the
CLI or querying its help therefore does not require the optional ASGI server.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from api.runtime import build_conversation_runtime
from core.cloud_consent_store import CloudConsentGrantService, SQLiteCloudConsentStore
from core.cloud_consent_approval import SQLiteOwnerApprovalReferenceStore
from core.authorization import AuthorizationDecision, AuthorizationRequest, Principal
from core.auth import BuiltInAuthService
from core.auth import BuiltInAuthService as TrustedBuiltInAuthService
from core.agent_execution_loop import AgentExecutionLoop
from core.production_security import ProductionSecurityContext
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from providers.authorized_agent_adapter import AuthorizedProviderAgentAdapter
from core.config import load_config
from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService
from core.device_agent import DeviceAgentService
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_runtime import build_inference_job_service
from core.provider_application_runtime import build_provider_application_runtime
from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from learning.service import OwnerLearningService
from core.resource_lifecycle import rollback_resources
from core.portable_paths import ensure_private_directory
from core.sqlite_recovery import require_healthy_sqlite_stores
from core.account_erasure_scheduler import AccountErasureScheduler
from core.account_erasure_ledger import AccountErasureLedger
from core.oauth_erasure_service import OAuthErasureService
from core.authorized_skill_proposals import AuthorizedSkillProposalService
from core.skill_improvement_proposals import SkillImprovementProposalStore
from core.skill_artifact_store import ImmutableSkillArtifactStore
from core.skill_proposal_evidence import SkillProposalEvidenceVerifier
from core.skill_proposal_promotion_gate import SkillProposalPromotionGate


def _cloud_consent_audit_writer(audit_writer):
    """Adapt cloud-consent lifecycle events to the durable authorization chain."""
    if not callable(audit_writer):
        raise TypeError("durable_cloud_consent_audit_writer_required")

    def write(event):
        if not isinstance(event, dict) or not isinstance(event.get("event"), str):
            raise TypeError("cloud_consent_audit_event_invalid")
        encoded = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        request = AuthorizationRequest(
            principal=Principal("yuki-cloud-consent-audit", "service"),
            action="cloud_consent:" + event["event"],
            resource="cloud-consent-event:sha256:" + fingerprint,
            risk="high",
        )
        decision = AuthorizationDecision(
            True, "cloud-consent-audit-" + fingerprint[:24],
            "host-audit", "durable_event_recorded",
        )
        return audit_writer(request, decision)

    return write


def _strict_security_required() -> bool:
    host = os.environ.get("YUKI_WEB_HOST", "127.0.0.1").strip()
    return (
        os.environ.get("YUKI_ENVIRONMENT", "").strip().lower() == "production"
        or os.environ.get("YUKI_WEB_ALLOW_PUBLIC_BIND", "").strip().lower() == "true"
        or host not in {"127.0.0.1", "localhost", "::1"}
    )


def create_app(*, production_security: ProductionSecurityContext | None = None,
               knowledge_tool_runtime_for_owner=None,
               account_erasure_scheduler: AccountErasureScheduler | None = None,
               account_erasure_ledger: AccountErasureLedger | None = None,
               oauth_erasure_service: OAuthErasureService | None = None,
               account_erasure_worker_id: str | None = None,
               account_erasure_interval_seconds: float = 30.0,
               semantic_embedder_for_owner=None,
               cloud_consent_grant_service: CloudConsentGrantService | None = None):
    """Build the ASGI application; public/production mode requires trusted host security.

    Strict mode exposes owner-scoped chat, provider selection and explicitly
    authorized cloud-consent management. Cloud inference remains fail-closed
    until the provider dispatch boundary consumes grants under shared policy.
    Specialist workers, MCP and sandbox execution remain disabled until their
    resource-owning boundaries are composed with the same security context.
    """
    strict_mode = _strict_security_required() or production_security is not None
    if account_erasure_scheduler is not None and not isinstance(
        account_erasure_scheduler, AccountErasureScheduler
    ):
        raise TypeError("account_erasure_scheduler_must_be_trusted_scheduler")
    if account_erasure_ledger is not None and not isinstance(
        account_erasure_ledger, AccountErasureLedger
    ):
        raise TypeError("account_erasure_ledger_must_be_trusted_ledger")
    if strict_mode and account_erasure_worker_id is not None:
        raise ValueError("production_erasure_supervision_requires_host_composed_adapters")
    if account_erasure_worker_id is not None and account_erasure_scheduler is not None:
        raise ValueError("account_erasure_worker_id_conflicts_with_injected_scheduler")
    if account_erasure_scheduler is not None and account_erasure_ledger is None:
        raise ValueError("account_erasure_scheduler_requires_explicit_shared_ledger")
    if account_erasure_scheduler is not None and (
        getattr(account_erasure_scheduler.supervisor, "ledger", None) is not account_erasure_ledger
    ):
        raise ValueError("account_erasure_scheduler_must_share_runtime_ledger")
    if knowledge_tool_runtime_for_owner is not None and not callable(knowledge_tool_runtime_for_owner):
        raise TypeError("knowledge_tool_runtime_for_owner must be callable")
    if knowledge_tool_runtime_for_owner is not None and not strict_mode:
        raise RuntimeError("knowledge_tool_runtime_requires_strict_production_security")
    if strict_mode and not isinstance(production_security, ProductionSecurityContext):
        raise RuntimeError("production_web_requires_trusted_central_security_bootstrap")
    config = load_config()
    workspace = ensure_private_directory(Path(config["workspace"]).expanduser())

    # Inspect existing databases before any constructor can initialize or migrate
    # them. Missing paths are normal first-run state; damaged/unsafe existing
    # stores stop startup without modifying their bytes.
    sqlite_stores = {
        "authentication": workspace / "auth.sqlite3",
        "skill_proposals": workspace / "skill-proposals.sqlite3",
    }
    if strict_mode:
        sqlite_stores.update({
            "cloud_consent": workspace / "cloud-consent.sqlite3",
            "cloud_approvals": workspace / "cloud-approvals.sqlite3",
        })
    if not strict_mode:
        sqlite_stores.update({
            "inference": workspace / "inference.sqlite3",
            "device_reservations": workspace / "device-reservations.sqlite3",
            "device_agent": workspace / "device-agent.sqlite3",
            "income_opportunities": workspace / "income-opportunities.sqlite3",
        })
    require_healthy_sqlite_stores(sqlite_stores)

    startup_resources = []
    provider_runtime = None
    try:
        auth = BuiltInAuthService(str(workspace / "auth.sqlite3"))
        skill_proposal_service = None
        if isinstance(auth, TrustedBuiltInAuthService):
            skill_proposal_store = SkillImprovementProposalStore(
                workspace / "skill-proposals.sqlite3",
            )
            skill_artifact_store = ImmutableSkillArtifactStore(
                ensure_private_directory(workspace / "skill-artifacts"),
            )
            skill_evidence_verifier = SkillProposalEvidenceVerifier(
                ensure_private_directory(workspace / "skill-evidence"),
            )
            skill_proposal_gate = SkillProposalPromotionGate(
                skill_proposal_store, skill_evidence_verifier,
                artifact_store=skill_artifact_store,
            )
            skill_proposal_service = AuthorizedSkillProposalService(
                auth, skill_proposal_store, skill_proposal_gate,
            )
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

        memory_consent_store = None
        memory_for_owner = None
        learning_service = None
        if not strict_mode:
            memory_consent_store = MemoryConsentStore(workspace / "memory-consent.json")
            memory_for_owner = OwnerMemoryContextFactory(
                workspace / "owner-memory",
                consent_for_owner=memory_consent_store.is_enabled,
            )
            learning_service = OwnerLearningService(workspace / "learning")
        provider_runtime = build_provider_application_runtime(
            config, state_path=workspace / "provider-selection.json", environ=os.environ,
        )
        startup_resources.append(provider_runtime)
        income_opportunities = None
        if not strict_mode:
            income_opportunities = SQLiteIncomeOpportunityStore(
                str(workspace / "income-opportunities.sqlite3")
            )
        device_pairing = None
        inference_jobs = None
        device_reservations = None
        device_agent = None
        specialists = None
        agent_loop_for_owner = None
        if strict_mode:
            def agent_loop_for_owner(owner_id: str) -> AgentExecutionLoop:
                principal = production_security.require_actor(owner_id)
                provider_adapter = AuthorizedProviderAgentAdapter(
                    provider_runtime.adapter,
                    authorization_gateway=production_security.authorization_gateway,
                    principal=principal,
                    policy_revision=production_security.policy_revision,
                )
                if knowledge_tool_runtime_for_owner is None:
                    guarded = GuardedToolRuntime(
                        {}, production_security.authorization_gateway,
                        principal=principal,
                        policy_revision=production_security.policy_revision,
                    )
                else:
                    # The deployment host owns Knowledge DB, workspace-root,
                    # mount-attestation, parser and repository construction.
                    # Never infer these trust anchors from config or model input.
                    guarded = knowledge_tool_runtime_for_owner(owner_id)
                    if not isinstance(guarded, GuardedToolRuntime):
                        raise TypeError("knowledge runtime factory must return GuardedToolRuntime")
                    if guarded.authorization_gateway is not production_security.authorization_gateway:
                        raise RuntimeError("knowledge runtime gateway does not match production security")
                    if guarded.principal != principal:
                        raise RuntimeError("knowledge runtime principal does not match authenticated owner")
                    if guarded.policy_revision != production_security.policy_revision:
                        raise RuntimeError("knowledge runtime policy revision is stale")
                    if (guarded.tool_names != frozenset({"knowledge_search"})
                            or guarded.context_required_tool_names != frozenset({"knowledge_search"})):
                        raise RuntimeError("knowledge runtime must expose only context-required knowledge_search")
                return AgentExecutionLoop(
                    provider_adapter,
                    StructuredToolProtocol(guarded),
                    stream_model=provider_adapter.stream_model,
                )
        else:
            inference_database = workspace / "inference.sqlite3"
            device_pairing = DevicePairingService(inference_database)
            device_reservations = DeviceResourceReservationService(
                workspace / "device-reservations.sqlite3",
                pairing_service=device_pairing,
            )
            device_agent = DeviceAgentService(
                workspace / "device-agent.sqlite3",
                device_pairing,
                reservation_service=device_reservations,
            )
            inference_jobs = build_inference_job_service(
                inference_database, device_pairing,
                reservation_service=device_reservations,
            )
            specialists = build_hosted_specialist_runtime(
                workspace, provider_runtime.adapter,
                provider_manager=provider_runtime.manager,
                learning_service=learning_service,
            )
        approval_store = None
        if strict_mode:
            if cloud_consent_grant_service is not None:
                raise ValueError("strict_cloud_consent_service_is_launcher_owned")
            approval_store = SQLiteOwnerApprovalReferenceStore(
                workspace / "cloud-approvals.sqlite3",
            )
            consent_store = SQLiteCloudConsentStore(
                workspace / "cloud-consent.sqlite3",
            )
            cloud_consent_grant_service = CloudConsentGrantService(
                consent_store,
                verify_owner_approval=approval_store.consume,
                audit=_cloud_consent_audit_writer(
                    production_security.authorization_gateway.audit_writer,
                ),
            )
        # Ownership of provider_runtime transfers to build_conversation_runtime
        # at this call. That builder marks exceptions after its rollback attempt;
        # pre-validation failures remain the launcher's responsibility.
        runtime = build_conversation_runtime(
            config,
            auth_service=auth,
            agent_loop=provider_runtime.agent_loop,
            provider_catalog=provider_runtime.catalog,
            provider_selector=provider_runtime.select,
            agent_loop_for_owner=agent_loop_for_owner,
            device_pairing=device_pairing,
            inference_jobs=inference_jobs,
            device_reservations=device_reservations,
            device_agent=device_agent,
            income_opportunities=income_opportunities,
            memory_consent_store=memory_consent_store,
            memory_for_owner=memory_for_owner,
            learning_service=learning_service,
            skill_proposal_service=skill_proposal_service,
            agent_coordinator=(specialists.coordinator if specialists is not None else None),
            agent_manifest_store=(specialists.manifest_store if specialists is not None else None),
            agent_activation_registry=(specialists.activation_registry if specialists is not None else None),
            agent_health_store=(specialists.health_store if specialists is not None else None),
            agent_deployment_supervisor=(specialists.deployment_supervisor if specialists is not None else None),
            specialist_tool_audit_store=(specialists.tool_audit_store if specialists is not None else None),
            event_inbox_store=(specialists.event_inbox_store if specialists is not None else None),
            production_security=production_security,
            require_central_authorization=strict_mode,
            knowledge_search_enabled=knowledge_tool_runtime_for_owner is not None,
            owned_resources=(provider_runtime,),
            account_erasure_scheduler=account_erasure_scheduler,
            account_erasure_ledger=account_erasure_ledger,
            oauth_erasure_service=oauth_erasure_service,
            semantic_embedder_for_owner=semantic_embedder_for_owner,
            cloud_consent_grant_service=cloud_consent_grant_service,
            cloud_consent_approval_store=approval_store,
        )
        # The runtime now owns the provider resources. If optional host
        # supervision cannot be composed, close the complete runtime once.
        startup_resources.clear()
        if not strict_mode:
            try:
                configure_revocation = getattr(runtime, "configure_device_revocation_supervision", None)
                configure_capacity = getattr(runtime, "configure_device_capacity_recovery", None)
                configure_reservations = getattr(
                    runtime, "configure_inference_reservation_recovery", None,
                )
                if callable(configure_revocation) and callable(configure_capacity):
                    configure_revocation()
                    configure_capacity()
                if callable(configure_reservations) and inference_jobs is not None:
                    configure_reservations()
            except Exception as startup_error:
                rollback_resources(startup_error, (runtime,))
                raise
        if account_erasure_worker_id is not None:
            try:
                runtime.configure_account_erasure_supervision(
                    worker_id=account_erasure_worker_id,
                    interval_seconds=account_erasure_interval_seconds,
                )
            except Exception as startup_error:
                rollback_resources(startup_error, (runtime,))
                raise
        return runtime
    except Exception as startup_error:
        # The API runtime owns and rolls back transferred resources once its
        # validation/composition boundary is entered. Avoid double-closing them.
        resources = (
            () if getattr(startup_error, "yuki_owned_resources_rolled_back", False)
            else tuple(startup_resources)
        )
        rollback_resources(startup_error, resources)
        raise


def main() -> int:
    """Run the local authenticated web app with conservative bind defaults."""
    try:
        import uvicorn
    except ImportError as exc:
        raise SystemExit(
            "Install the optional web server: python -m pip install -r requirements-web.txt"
        ) from exc

    host = os.environ.get("YUKI_WEB_HOST", "127.0.0.1").strip()
    if host not in {"127.0.0.1", "localhost", "::1"} and (
        os.environ.get("YUKI_WEB_ALLOW_PUBLIC_BIND") != "true"
    ):
        raise SystemExit(
            "Public binding is disabled. Set YUKI_WEB_ALLOW_PUBLIC_BIND=true "
            "only behind a trusted TLS reverse proxy."
        )
    try:
        port = int(os.environ.get("YUKI_WEB_PORT", "8000"))
    except ValueError as exc:
        raise SystemExit("YUKI_WEB_PORT must be an integer.") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("YUKI_WEB_PORT must be between 1 and 65535.")

    uvicorn.run(create_app(), host=host, port=port, lifespan="on")
    return 0
