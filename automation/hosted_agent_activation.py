"""Trusted hosted specialist handler bindings for manifest activation.

This module composes only host-owned handlers. Approved manifests can pin an
existing handler and request a subset of its declared authority; they cannot
supply Python code, imports, tool implementations, or provider credentials.
"""
from __future__ import annotations

from pathlib import Path

from automation.agent_activation import (
    AgentActivationRegistry,
    TrustedHandlerBinding,
)
from automation.agent_catalog import AgentManifestStore
from automation.agent_coordinator import SpecialistAgent
from automation.specialist_catalog import (
    build_specialist_agents,
    build_specialist_handlers,
)
from automation.specialist_worker import build_provider_specialist_handlers, observe_provider_handler
from automation.provider_health import ProviderHealthStore


class _CurrentProviderProxy:
    """Resolve the selected provider for each invocation without owning it."""

    def __init__(self, provider_manager) -> None:
        current = getattr(provider_manager, "current_provider", None)
        if not callable(current):
            raise TypeError("provider_manager_must_expose_current_provider")
        self._provider_manager = provider_manager

    def _current(self):
        provider = self._provider_manager.current_provider()
        if not callable(getattr(provider, "generate", None)) or not callable(
            getattr(provider, "is_available", None)
        ):
            raise RuntimeError("selected_provider_contract_invalid")
        return provider

    def is_available(self) -> bool:
        return self._current().is_available()

    def generate(self, prompt: str) -> str:
        return self._current().generate(prompt)


def build_hosted_agent_activation_registry(
    workspace: str | Path,
    *,
    provider_manager,
    manifest_store: AgentManifestStore,
    provider_health_store: ProviderHealthStore | None = None,
) -> AgentActivationRegistry:
    """Build the digest-pinned activation registry for all curated profiles.

    The returned registry starts with no active agents. An authenticated
    administrator must approve a manifest and explicitly activate its exact
    digest before a future worker runtime can resolve that profile.
    """
    if not isinstance(manifest_store, AgentManifestStore):
        raise TypeError("manifest_store_must_be_agent_manifest_store")
    root = Path(workspace).expanduser()
    root.mkdir(parents=True, exist_ok=True)

    roles = ("research", "coding", "testing", "reporting")
    base_agents = tuple(
        SpecialistAgent(
            agent_id=role,
            name=f"Yuki {role.title()} Generalist",
            capabilities=frozenset({role}),
            action="emit",
        )
        for role in roles
    )
    specialist_agents = build_specialist_agents()
    agents = (*base_agents, *specialist_agents)

    if provider_health_store is not None and not isinstance(provider_health_store, ProviderHealthStore):
        raise TypeError("provider_health_store_must_be_provider_health_store")
    provider_proxy = _CurrentProviderProxy(provider_manager)
    role_handlers = build_provider_specialist_handlers(provider_proxy)
    handlers = {
        **role_handlers,
        **build_specialist_handlers(role_handlers),
    }
    expected_ids = {agent.agent_id for agent in agents}
    if set(handlers) != expected_ids:
        raise RuntimeError("host_specialist_handler_catalog_mismatch")
    if provider_health_store is not None:
        handlers = {
            agent_id: observe_provider_handler(
                handler, health_store=provider_health_store,
                provider_id="selected-provider", agent_id=agent_id,
                probe=provider_proxy.is_available,
            )
            for agent_id, handler in handlers.items()
        }

    bindings = {
        agent.agent_id: TrustedHandlerBinding(
            handler=handlers[agent.agent_id],
            capabilities=agent.capabilities,
            permissions=agent.permissions,
        )
        for agent in agents
    }
    return AgentActivationRegistry(
        str(root / "agent-activations.sqlite3"),
        manifest_store,
        bindings,
    )
