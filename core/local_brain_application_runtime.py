"""Local Brain application composition and ownership.

The local terminal uses one object to compose its provider, durable specialist
workers, planner, and Brain service. Worker services borrow the provider; this
runtime retains ownership until the terminal exits. No worker cycle is started
automatically.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from automation.local_worker_runtime import LocalWorkerRuntime, build_local_worker_runtime
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from automation.specialist_catalog import SpecialistIntentPlanner
from core.brain_runtime import BrainRuntime
from core.config import load_config
from core.planner import Planner
from core.resource_lifecycle import ResourceLifecycle, rollback_resources
from core.provider_application_runtime import (
    ProviderApplicationRuntime,
    build_provider_application_runtime,
)


class LocalBrainApplicationRuntime:
    """Own the local Brain's provider lifecycle and expose composed services."""

    def __init__(
        self,
        provider_runtime: ProviderApplicationRuntime,
        workers: LocalWorkerRuntime,
        brain: BrainRuntime,
    ) -> None:
        if not callable(getattr(provider_runtime, "close", None)):
            raise TypeError("provider_runtime must expose close()")
        if not isinstance(workers, LocalWorkerRuntime):
            raise TypeError("workers must be a LocalWorkerRuntime")
        if not isinstance(brain, BrainRuntime):
            raise TypeError("brain must be a BrainRuntime")
        if not callable(getattr(workers.supervisor, "close", None)):
            raise TypeError("worker supervisor must expose close()")
        self._provider_runtime = provider_runtime
        self._workers = workers
        self._brain = brain
        # Worker cycles borrow the provider; drain them before provider teardown.
        self._lifecycle = ResourceLifecycle((provider_runtime,))

    def _ensure_open(self) -> None:
        if self._lifecycle.closed:
            raise RuntimeError("local_brain_application_runtime_closed")

    @property
    def provider_runtime(self) -> ProviderApplicationRuntime:
        """Return the owned provider runtime while this application is open."""
        self._ensure_open()
        return self._provider_runtime

    @property
    def workers(self) -> LocalWorkerRuntime:
        """Return worker services while their owning application is open."""
        self._ensure_open()
        return self._workers

    @property
    def brain(self) -> BrainRuntime:
        """Return the Brain service while its owning application is open."""
        self._ensure_open()
        return self._brain

    @property
    def provider(self) -> Any:
        """Return the currently selected provider as a borrowed resource."""
        self._ensure_open()
        if self._provider_runtime.closed:
            raise RuntimeError("local_brain_application_runtime_closed")
        return self._provider_runtime.adapter.provider

    @property
    def closed(self) -> bool:
        return self._lifecycle.closed

    def close(self) -> None:
        """Drain active worker cycles before releasing the shared provider."""
        self._lifecycle.close(before_close=self._workers.supervisor.close)


def build_local_brain_application_runtime(
    config: dict[str, Any] | None = None,
    *,
    workspace: str | Path | None = None,
    allow_cloud: bool = False,
    cloud_authorization_gateway: Any | None = None,
    cloud_principal: Any | None = None,
    cloud_policy_revision: str | None = None,
) -> LocalBrainApplicationRuntime:
    """Compose local provider, durable workers and Brain with startup rollback."""
    if type(allow_cloud) is not bool:
        raise ValueError("allow_cloud must be a boolean")
    resolved_config = load_config() if config is None else config
    if not isinstance(resolved_config, dict):
        raise TypeError("config must be a dictionary")
    configured_workspace = workspace if workspace is not None else resolved_config.get("workspace")
    if not isinstance(configured_workspace, (str, Path)) or not str(configured_workspace).strip():
        raise ValueError("workspace must be a non-empty path")
    max_steps = resolved_config.get("max_agent_steps")
    if type(max_steps) is not int or not 1 <= max_steps <= 10:
        raise ValueError("max_agent_steps must be an integer from 1 to 10")
    root = Path(configured_workspace).expanduser()
    root.mkdir(parents=True, exist_ok=True)

    provider_runtime = build_provider_application_runtime(
        resolved_config,
        state_path=root / "provider-selection.json",
        cloud_authorization_gateway=cloud_authorization_gateway,
        cloud_principal=cloud_principal,
        cloud_policy_revision=cloud_policy_revision,
    )
    workers = None
    try:
        hosted_specialists = build_hosted_specialist_runtime(
            root, provider_runtime.adapter, provider_manager=provider_runtime.manager,
        )
        workers = build_local_worker_runtime(
            root,
            provider_manager=provider_runtime.manager,
            activation_registry=hosted_specialists.activation_registry,
            agent_health_store=hosted_specialists.health_store,
            provider_health_store=hosted_specialists.provider_health_store,
            allow_cloud=allow_cloud,
        )
        planner = SpecialistIntentPlanner(Planner(max_steps=max_steps))
        brain = BrainRuntime(planner, workers)
        return LocalBrainApplicationRuntime(provider_runtime, workers, brain)
    except Exception as startup_error:
        # Workers borrow the provider: reverse-order rollback stops workers first.
        # Failed closes remain attached to the original exception for retry.
        resources = (provider_runtime,) if workers is None else (
            provider_runtime, workers.supervisor,
        )
        rollback_resources(startup_error, resources)
        raise
