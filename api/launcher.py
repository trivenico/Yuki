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
from core.device_agent import DeviceAgentService
from core.device_task_queue import DeviceTaskQueue
from core.device_capability_grants import DeviceCapabilityGrantStore
from core.income_opportunities import SQLiteIncomeOpportunityStore
from core.inference_jobs import InferenceJobService
from core.provider_application_runtime import build_provider_application_runtime
from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory


def create_app():
    """Build the authenticated ASGI application without starting a server."""
    config = load_config()
    workspace = Path(config["workspace"]).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)

    startup_resources = []
    provider_runtime = None
    try:
        auth = BuiltInAuthService(str(workspace / "auth.sqlite3"))
        startup_resources.append(auth)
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

        provider_runtime = build_provider_application_runtime(
            config, state_path=workspace / "provider-selection.json", environ=os.environ,
        )
        startup_resources.append(provider_runtime)
        inference_database = workspace / "inference.sqlite3"
        device_pairing = DevicePairingService(inference_database)
        inference_jobs = InferenceJobService(inference_database, device_pairing)
        device_agent = DeviceAgentService(workspace / "device-agent.sqlite3", device_pairing)
        # The store is composed with an intentionally empty reviewed allowlist.
        # Owners can inspect/manage grants, but every capability remains denied
        # until a versioned handler manifest and restricted executor are reviewed.
        device_capability_grants = DeviceCapabilityGrantStore(
            inference_database, device_pairing, allowed_capabilities=(),
        )
        device_task_queue = DeviceTaskQueue(
            inference_database, device_pairing,
            capability_authorizer=device_capability_grants,
        )
        income_opportunities = SQLiteIncomeOpportunityStore(
            str(workspace / "income-opportunities.sqlite3")
        )
        return build_conversation_runtime(
            config,
            auth_service=auth,
            agent_loop=provider_runtime.agent_loop,
            provider_catalog=provider_runtime.catalog,
            provider_selector=provider_runtime.select,
            device_pairing=device_pairing,
            inference_jobs=inference_jobs,
            device_agent=device_agent,
            device_task_queue=device_task_queue,
            device_capability_grants=device_capability_grants,
            income_opportunities=income_opportunities,
            memory_for_owner=memory_for_owner,
            memory_consent_store=memory_consent_store,
            owned_resources=(provider_runtime,),
        )
    except Exception:
        # Roll back every resource whose construction completed. Cleanup is
        # best-effort here so the original startup exception remains primary.
        for resource in reversed(startup_resources):
            close = getattr(resource, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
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
