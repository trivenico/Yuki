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
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.resource_lifecycle import ResourceLifecycle, ResourceShutdownError
from providers.agent_adapter import ProviderAgentAdapter
from providers.factory import create_provider
from providers.runtime_manager import ProviderRuntimeManager
from automation.provider_health import ProviderHealthStore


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
        health_store: ProviderHealthStore | None = None,
    ) -> None:
        if manager is None or not callable(getattr(manager, "close", None)):
            raise TypeError("manager must expose close()")
        if adapter is None or agent_loop is None:
            raise TypeError("adapter and agent_loop are required")
        self.manager = manager
        self.adapter = adapter
        self.agent_loop = agent_loop
        if health_store is not None and not isinstance(health_store, ProviderHealthStore):
            raise TypeError("health_store must be a ProviderHealthStore")
        self.health_store = health_store
        # The provider passed into ProviderRuntimeManager is caller-owned; the
        # manager owns only providers it creates during persisted selection/switches.
        self._lifecycle = ResourceLifecycle((initial_provider, manager))

    @property
    def closed(self) -> bool:
        return self._lifecycle.closed

    @property
    def selected_provider_id(self) -> str:
        """Return the normalized provider identifier selected by the manager."""
        config = getattr(self.manager, "config", None)
        provider_id = config.get("provider") if isinstance(config, dict) else None
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise RuntimeError("selected_provider_id_unavailable")
        return provider_id.strip().lower()

    def record_provider_probe(self, *, available: bool) -> None:
        """Persist the result of an explicit live provider probe."""
        if self.closed:
            raise RuntimeError("provider_application_runtime_closed")
        if self.health_store is None:
            raise RuntimeError("provider_health_store_unavailable")
        self.health_store.record_probe(
            provider_id=self.selected_provider_id,
            available=available,
        )

    def provider_health(self) -> dict[str, Any]:
        """Return persisted health for the currently selected provider."""
        if self.closed:
            raise RuntimeError("provider_application_runtime_closed")
        if self.health_store is None:
            raise RuntimeError("provider_health_store_unavailable")
        return next(
            (item for item in self.health_store.snapshot()
             if item["provider_id"] == self.selected_provider_id),
            {
                "provider_id": self.selected_provider_id,
                "circuit_state": "closed",
                "probe_fresh": False,
                "available": False,
                "consecutive_failures": 0,
                "outcome_count": 0,
                "success_rate": None,
                "median_latency_ms": None,
            },
        )

    def catalog(self) -> list[dict[str, Any]]:
        if self.closed:
            raise RuntimeError("provider_application_runtime_closed")
        return self.manager.catalog()

    def select(self, provider_name: str) -> dict[str, Any]:
        if self.closed:
            raise RuntimeError("provider_application_runtime_closed")
        selected = self.manager.select(provider_name)
        # A provider switch invalidates any earlier probe for that dependency.
        # The operator must explicitly verify the newly selected provider before
        # health-gated specialist tasks can invoke it.
        if self.health_store is not None:
            self.health_store.record_probe(
                provider_id=self.selected_provider_id, available=False,
            )
        return selected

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
) -> ProviderApplicationRuntime:
    """Construct the shared provider stack, rolling back partial startup safely."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary")
    if not isinstance(state_path, (str, Path)):
        raise TypeError("state_path must be a path")
    environment = os.environ if environ is None else environ
    provider = create_provider(config, environ=environment)
    manager = None
    initial_provider = provider
    health_store = None
    try:
        adapter = ProviderAgentAdapter(provider)
        manager = ProviderRuntimeManager(
            config, adapter, Path(state_path).expanduser(), environ=environment,
        )
        health_store = ProviderHealthStore(
            str(Path(state_path).expanduser().with_name("provider-health.sqlite3")),
        )
        # The manager owns providers it creates during selection. The initial
        # provider remains separately owned by this application runtime.
        provider = None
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
            health_store=health_store,
        )
    except Exception:
        if manager is not None:
            for resource in (manager, initial_provider):
                close = getattr(resource, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
        elif initial_provider is not None:
            close = getattr(initial_provider, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        raise
