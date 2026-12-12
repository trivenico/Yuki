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
    ) -> None:
        if manager is None or not callable(getattr(manager, "close", None)):
            raise TypeError("manager must expose close()")
        if adapter is None or agent_loop is None:
            raise TypeError("adapter and agent_loop are required")
        self.manager = manager
        self.adapter = adapter
        self.agent_loop = agent_loop
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def catalog(self) -> list[dict[str, Any]]:
        if self._closed:
            raise RuntimeError("provider_application_runtime_closed")
        return self.manager.catalog()

    def select(self, provider_name: str) -> dict[str, Any]:
        if self._closed:
            raise RuntimeError("provider_application_runtime_closed")
        return self.manager.select(provider_name)

    def close(self) -> None:
        if self._closed:
            return
        self.manager.close()
        self._closed = True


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
    try:
        adapter = ProviderAgentAdapter(provider)
        manager = ProviderRuntimeManager(
            config, adapter, Path(state_path).expanduser(), environ=environment,
        )
        # The manager owns the initial provider and every subsequently selected
        # provider. Do not close the initial provider separately after this point.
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
        return ProviderApplicationRuntime(manager, adapter, agent_loop)
    except Exception:
        if manager is not None:
            try:
                manager.close()
            except Exception:
                pass
        elif provider is not None:
            close = getattr(provider, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
        raise
