"""Canonical local web-server composition for Yuki.

The module is imported only for the explicit `yuki web` command. Importing the
CLI or querying its help therefore does not require the optional ASGI server.
"""
from __future__ import annotations

import os
from pathlib import Path

from api.runtime import build_conversation_runtime
from core.auth import BuiltInAuthService
from core.config import load_config
from core.device_pairing import DevicePairingService
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_runtime import build_inference_job_service
from core.provider_application_runtime import build_provider_application_runtime
from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from learning.service import OwnerLearningService
from core.resource_lifecycle import rollback_resources
from core.portable_paths import ensure_private_directory


def create_app():
    """Build the authenticated ASGI application without starting a server."""
    config = load_config()
    workspace = Path(config["workspace"]).expanduser()
    ensure_private_directory(workspace)

    startup_resources = []
    provider_runtime = None
    try:
        auth = BuiltInAuthService(str(workspace / "auth.sqlite3"))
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
        inference_database = workspace / "inference.sqlite3"
        device_pairing = DevicePairingService(inference_database)
        inference_jobs = build_inference_job_service(inference_database, device_pairing)
        income_opportunities = SQLiteIncomeOpportunityStore(
            str(workspace / "income-opportunities.sqlite3")
        )
        specialists = build_hosted_specialist_runtime(
            workspace, provider_runtime.adapter,
            provider_manager=provider_runtime.manager,
            learning_service=learning_service,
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
            device_pairing=device_pairing,
            inference_jobs=inference_jobs,
            income_opportunities=income_opportunities,
            memory_consent_store=memory_consent_store,
            memory_for_owner=memory_for_owner,
            learning_service=learning_service,
            agent_coordinator=specialists.coordinator,
            agent_manifest_store=specialists.manifest_store,
            agent_activation_registry=specialists.activation_registry,
            agent_health_store=specialists.health_store,
            agent_deployment_supervisor=specialists.deployment_supervisor,
            specialist_tool_audit_store=specialists.tool_audit_store,
            event_inbox_store=specialists.event_inbox_store,
            owned_resources=(provider_runtime,),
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
