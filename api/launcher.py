"""Canonical local web-server composition for Yuki.

The module is imported only for the explicit `yuki web` command. Importing the
CLI or querying its help therefore does not require the optional ASGI server.
"""
from __future__ import annotations

import os
from pathlib import Path

from api.runtime import build_conversation_runtime
from core.auth import BuiltInAuthService
from core.agent_execution_loop import AgentExecutionLoop
from core.production_security import ProductionSecurityContext
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from providers.authorized_agent_adapter import AuthorizedProviderAgentAdapter
from core.config import load_config
from core.device_pairing import DevicePairingService
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_runtime import build_inference_job_service
from core.provider_application_runtime import build_provider_application_runtime
from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from learning.service import OwnerLearningService
from automation.learning_reconciliation import LearningReconciliationWorker
from automation.learning_reconciliation_supervisor import LearningReconciliationSupervisor
from automation.maintenance_lease import SQLiteMaintenanceLeaseStore
from core.resource_lifecycle import rollback_resources
from core.portable_paths import ensure_private_directory


def _strict_security_required() -> bool:
    host = os.environ.get("YUKI_WEB_HOST", "127.0.0.1").strip()
    return (
        os.environ.get("YUKI_ENVIRONMENT", "").strip().lower() == "production"
        or os.environ.get("YUKI_WEB_ALLOW_PUBLIC_BIND", "").strip().lower() == "true"
        or host not in {"127.0.0.1", "localhost", "::1"}
    )


def create_app(*, production_security: ProductionSecurityContext | None = None):
    """Build the ASGI application; public/production mode requires trusted host security.

    Strict mode currently exposes owner-scoped chat and provider selection only.
    Specialist workers, MCP and sandbox execution remain disabled until their
    resource-owning boundaries are composed with the same security context.
    """
    strict_mode = _strict_security_required() or production_security is not None
    if strict_mode and not isinstance(production_security, ProductionSecurityContext):
        raise RuntimeError("production_web_requires_trusted_central_security_bootstrap")
    config = load_config()
    workspace = ensure_private_directory(Path(config["workspace"]).expanduser())

    startup_resources = []
    provider_runtime = None
    try:
        auth = BuiltInAuthService(
            str(workspace / "auth.sqlite3"), single_owner_mode=True,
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
        # This deployment is a private single-owner instance. Refuse to silently
        # operate a legacy workspace containing multiple accounts.
        auth.assert_single_owner()

        memory_consent_store = None
        memory_for_owner = None
        learning_service = None
        learning_supervisor = None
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
                guarded = GuardedToolRuntime(
                    {}, production_security.authorization_gateway,
                    principal=principal,
                    policy_revision=production_security.policy_revision,
                )
                return AgentExecutionLoop(
                    provider_adapter,
                    StructuredToolProtocol(guarded),
                    stream_model=provider_adapter.stream_model,
                )
        else:
            inference_database = workspace / "inference.sqlite3"
            device_pairing = DevicePairingService(inference_database)
            inference_jobs = build_inference_job_service(inference_database, device_pairing)
            reconciliation_flag = os.environ.get(
                "YUKI_ENABLE_LOCAL_LEARNING_RECONCILIATION", "false"
            ).strip().lower()
            if reconciliation_flag not in {"true", "false"}:
                raise RuntimeError("YUKI_ENABLE_LOCAL_LEARNING_RECONCILIATION must be true or false")
            reconciliation_authorizer = None
            configured_owner_id = None
            if reconciliation_flag == "true":
                if learning_service is None:
                    raise RuntimeError("local_learning_reconciliation_requires_non_production_learning_service")
                active_owner_ids = auth.list_active_user_ids(limit=2)
                if len(active_owner_ids) != 1:
                    raise RuntimeError("local_learning_reconciliation_requires_exactly_one_active_owner")
                configured_owner_id = active_owner_ids[0]

                def reconciliation_authorizer(owner_id: str) -> bool:
                    try:
                        return (
                            owner_id == configured_owner_id
                            and auth.assert_single_owner() == 1
                            and auth.list_active_user_ids(limit=2) == (configured_owner_id,)
                            and learning_service.consent_for_owner(configured_owner_id)[0] is True
                        )
                    except Exception:
                        return False

            specialists = build_hosted_specialist_runtime(
                workspace, provider_runtime.adapter,
                provider_manager=provider_runtime.manager,
                learning_service=learning_service,
                learning_reconciliation_authorize=reconciliation_authorizer,
            )
            if reconciliation_flag == "true":
                def reconciliation_owner_source():
                    if reconciliation_authorizer(configured_owner_id):
                        return (configured_owner_id,)
                    return ()

                worker = LearningReconciliationWorker(
                    specialists.task_runtime,
                    owner_authorizer=reconciliation_authorizer,
                    max_owners_per_run=1,
                )
                maintenance_lease_store = SQLiteMaintenanceLeaseStore(
                    str(workspace / "maintenance-leases.sqlite3")
                )
                learning_supervisor = LearningReconciliationSupervisor(
                    worker,
                    owner_source=reconciliation_owner_source,
                    interval_seconds=300,
                    max_backoff_seconds=3600,
                    batch_size=100,
                    lease_store=maintenance_lease_store,
                    lease_ttl_seconds=900,
                )
        # Ownership of provider_runtime transfers to build_conversation_runtime
        # at this call. That builder marks exceptions after its rollback attempt;
        # pre-validation failures remain the launcher's responsibility.
        return build_conversation_runtime(
            config,
            auth_service=auth,
            agent_loop=provider_runtime.agent_loop,
            provider_catalog=provider_runtime.catalog,
            provider_selector=provider_runtime.select,
            agent_loop_for_owner=agent_loop_for_owner,
            device_pairing=device_pairing,
            inference_jobs=inference_jobs,
            income_opportunities=income_opportunities,
            memory_consent_store=memory_consent_store,
            memory_for_owner=memory_for_owner,
            learning_service=learning_service,
            agent_coordinator=(specialists.coordinator if specialists is not None else None),
            agent_manifest_store=(specialists.manifest_store if specialists is not None else None),
            agent_activation_registry=(specialists.activation_registry if specialists is not None else None),
            agent_health_store=(specialists.health_store if specialists is not None else None),
            agent_deployment_supervisor=(specialists.deployment_supervisor if specialists is not None else None),
            specialist_tool_audit_store=(specialists.tool_audit_store if specialists is not None else None),
            event_inbox_store=(specialists.event_inbox_store if specialists is not None else None),
            production_security=production_security,
            require_central_authorization=strict_mode,
            owned_resources=(
                (provider_runtime, learning_supervisor)
                if learning_supervisor is not None else (provider_runtime,)
            ),
            startup_resources=(
                (learning_supervisor,) if learning_supervisor is not None else ()
            ),
        )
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
