"""Local Brain application composition and ownership.

This runtime composes provider selection, durable specialist tasks, and the
bounded planner. Workers resolve the selected provider through the manager,
rather than retaining a stale provider object after an explicit provider switch.
No worker cycle is started automatically.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from automation.local_worker_runtime import (
    LOCAL_OPERATOR_ACTOR,
    LocalWorkerRuntime,
    build_local_worker_runtime,
)
from automation.specialist_catalog import SpecialistIntentPlanner
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime
from core.brain_runtime import BrainRuntime
from core.authorization import Principal
from core.config import load_config
from core.planner import Planner
from core.provider_application_runtime import (
    ProviderApplicationRuntime,
    build_provider_application_runtime,
)
from core.resource_lifecycle import ResourceLifecycle
from core.owner_erasure_fence import OwnerErasureFence


class LocalBrainApplicationRuntime:
    """Own the local Brain provider lifecycle and expose composed services."""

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
        self.provider_runtime = provider_runtime
        self.workers = workers
        self.brain = brain
        # Reverse-order teardown closes specialist handlers before the provider
        # manager they borrow. Failed closes remain retryable.
        self._lifecycle = ResourceLifecycle(
            (provider_runtime, workers), stop_on_error=True,
        )

    @property
    def provider(self) -> Any:
        """Return the currently selected provider as a borrowed resource."""
        if self.provider_runtime.closed:
            raise RuntimeError("local_brain_application_runtime_closed")
        return self.provider_runtime.manager.current_provider()

    @property
    def closed(self) -> bool:
        return self._lifecycle.closed

    def close(self) -> None:
        """Close worker-owned handlers before releasing shared provider resources."""
        self._lifecycle.close()


def build_local_brain_application_runtime(
    config: dict[str, Any] | None = None,
    *,
    workspace: str | Path | None = None,
    owner_actor_id: str = LOCAL_OPERATOR_ACTOR,
    erasure_fence: OwnerErasureFence | None = None,
    cloud_authorization_gateway: Any | None = None,
    cloud_principal: Principal | None = None,
    cloud_policy_revision: str | None = None,
) -> LocalBrainApplicationRuntime:
    """Compose local provider, durable workers and Brain with startup rollback."""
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
    if erasure_fence is None:
        erasure_fence = OwnerErasureFence(root / "owner-erasure.sqlite3")

    provider_runtime = build_provider_application_runtime(
        resolved_config,
        state_path=root / "provider-selection.json",
        cloud_authorization_gateway=cloud_authorization_gateway,
        cloud_principal=cloud_principal,
        cloud_policy_revision=cloud_policy_revision,
    )
    workers = None
    try:
        # Provider-backed handlers resolve the active provider per task, so a
        # later operator-approved provider switch applies only to new tasks.
        hosted_specialists = build_hosted_specialist_runtime(
            root, provider_manager=provider_runtime.manager,
        )
        workers = build_local_worker_runtime(
            root,
            provider_manager=provider_runtime.manager,
            allow_cloud=False,
            activation_registry=hosted_specialists.activation_registry,
            agent_health_store=hosted_specialists.health_store,
            provider_health_store=hosted_specialists.provider_health_store,
            owner_actor_id=owner_actor_id,
            erasure_fence=erasure_fence,
        )
        planner = SpecialistIntentPlanner(Planner(max_steps=max_steps))
        brain = BrainRuntime(planner, workers)
        return LocalBrainApplicationRuntime(provider_runtime, workers, brain)
    except Exception as startup_error:
        resources = (provider_runtime,) if workers is None else (provider_runtime, workers)
        try:
            ResourceLifecycle(resources, stop_on_error=True).close()
        except Exception as cleanup_error:
            raise startup_error from cleanup_error
        raise
