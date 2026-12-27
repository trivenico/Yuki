"""Shared provider and model-loop composition for Yuki application surfaces.

This runtime owns the provider manager, adapter, and bounded conversation loop.
Surface launchers may borrow these services, but must retain the runtime until
their application lifecycle has completed.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from core.agent_execution_loop import AgentExecutionLoop
from core.authorization import Principal
from core.guarded_tool_runtime import GuardedToolRuntime
from core.resource_lifecycle import ResourceLifecycle, ResourceShutdownError
from core.structured_tool_protocol import StructuredToolProtocol
from providers.agent_adapter import ProviderAgentAdapter
from providers.factory import create_provider
from providers.runtime_manager import ProviderRuntimeManager


class DenyAllTools:
    """Default application policy: model responses cannot execute tools."""

    @staticmethod
    def authorize_tool(name: str) -> bool:
        return False


class ProviderApplicationRuntime:
    """Own the process-level provider manager and its shared agent adapter."""

    def __init__(
        self,
        manager: ProviderRuntimeManager,
        adapter: ProviderAgentAdapter,
        agent_loop: AgentExecutionLoop,
        *,
        initial_provider: Any | None = None,
    ) -> None:
        if manager is None or not callable(getattr(manager, "close", None)):
            raise TypeError("manager must expose close()")
        if adapter is None or agent_loop is None:
            raise TypeError("adapter and agent_loop are required")
        self.manager = manager
        self.adapter = adapter
        self.agent_loop = agent_loop
        # Manager-created providers are closed by the manager; the original
        # provider is separately owned by this application runtime.
        self._lifecycle = ResourceLifecycle((initial_provider, manager))

    @property
    def closed(self) -> bool:
        return self._lifecycle.closed

    def catalog(self) -> list[dict[str, Any]]:
        if self.closed:
            raise RuntimeError("provider_application_runtime_closed")
        return self.manager.catalog()

    def select(self, provider_name: str) -> dict[str, Any]:
        if self.closed:
            raise RuntimeError("provider_application_runtime_closed")
        return self.manager.select(provider_name)

    def close(self) -> None:
        try:
            self._lifecycle.close()
        except ResourceShutdownError as exc:
            raise RuntimeError(
                "Provider application shutdown failed; successful cleanup is retained for retry."
            ) from exc


def build_provider_application_runtime(
    config: dict[str, Any],
    *,
    state_path: str | Path,
    environ: Mapping[str, str] | None = None,
    cloud_authorization_gateway: Any | None = None,
    cloud_principal: Principal | None = None,
    cloud_policy_revision: str | None = None,
) -> ProviderApplicationRuntime:
    """Construct the shared provider stack, rolling back partial startup safely."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary")
    if not isinstance(state_path, (str, Path)):
        raise TypeError("state_path must be a path")
    environment = os.environ if environ is None else environ
    cloud_auth = (cloud_authorization_gateway, cloud_principal, cloud_policy_revision)
    if any(value is not None for value in cloud_auth) and not all(value is not None for value in cloud_auth):
        raise TypeError("cloud authorization requires gateway, principal and policy revision together.")
    if cloud_principal is not None and not isinstance(cloud_principal, Principal):
        raise TypeError("cloud_principal must be an authenticated Principal.")
    configured_provider = str(config.get("provider", "openai")).strip().lower()
    if cloud_authorization_gateway is not None and configured_provider != "hybrid":
        raise ValueError("cloud authorization dependencies are only valid for the hybrid provider.")

    def provider_factory(provider_config, *, environ):
        selected = str(provider_config.get("provider", "openai")).strip().lower()
        if cloud_authorization_gateway is None or selected != "hybrid":
            return create_provider(provider_config, environ=environ)
        return create_provider(
            provider_config, environ=environ,
            cloud_authorization_gateway=cloud_authorization_gateway,
            cloud_principal=cloud_principal,
            cloud_policy_revision=cloud_policy_revision,
        )

    initial_provider = provider_factory(config, environ=environment)
    manager = None
    try:
        adapter = ProviderAgentAdapter(initial_provider)
        manager = ProviderRuntimeManager(
            config, adapter, Path(state_path).expanduser(), environ=environment,
            provider_factory=provider_factory,
        )
        protocol = StructuredToolProtocol(GuardedToolRuntime({}, DenyAllTools()))
        agent_loop = AgentExecutionLoop(
            adapter,
            protocol,
            stream_model=adapter.stream_model,
            max_model_turns=8,
            max_tool_calls=1,
            max_duration_seconds=120,
        )
        return ProviderApplicationRuntime(
            manager, adapter, agent_loop, initial_provider=initial_provider,
        )
    except Exception:
        for resource in (manager, initial_provider):
            close = getattr(resource, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        raise
