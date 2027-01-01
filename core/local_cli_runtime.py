"""Local CLI composition for durable, owner-scoped assistant conversations.

The CLI deliberately starts with an empty guarded tool registry. Persistent chat
uses the shared conversation application runtime used by the API, but does not
grant the terminal an implicit ability to execute tools.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Callable

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.guarded_tool_runtime import GuardedToolRuntime
from core.local_owner_identity import load_or_create_local_owner_id
from core.owner_erasure_fence import OwnerErasureFence
from core.owner_memory_service import OwnerMemoryService
from core.resource_lifecycle import ResourceLifecycle
from core.portable_paths import desktop_data_root, workspace_path
from companion.memory import MemoryConsentStore
from companion.secure_memory import EncryptedMemoryStore
from ui.desktop.storage import prepare_private_desktop_root
from core.structured_tool_protocol import StructuredToolProtocol
from providers.agent_adapter import ProviderAgentAdapter
from providers.factory import create_provider


class _DenyAllLocalTools:
    """No CLI tool can run until an explicit, separately reviewed registry exists."""

    def authorize_tool(self, name: str) -> bool:
        return False


# Preserve the established import name while sharing the actual runtime type.
LocalConversationRuntime = ConversationApplicationRuntime


def build_local_memory_service(config: dict[str, Any], owner_id: str) -> OwnerMemoryService:
    """Compose explicit-consent encrypted memory for the local CLI principal."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary.")
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
        raise ValueError("local owner identity is invalid.")

    profile_root = prepare_private_desktop_root(desktop_data_root())
    configured_workspace = config.get("workspace")
    workspace = workspace_path(
        str(configured_workspace) if configured_workspace
        else str(profile_root / "workspace")
    )
    erasure_fence = OwnerErasureFence(workspace / "owner-erasure.sqlite3")
    consent = MemoryConsentStore(profile_root / "memory-consent.json")

    def encrypted_store(path: Path, owner: str) -> EncryptedMemoryStore:
        owner_key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        return EncryptedMemoryStore(path, keyring_account="owner-" + owner_key)

    return OwnerMemoryService(
        profile_root / "memory", consent,
        store_factory=encrypted_store,
        erasure_fence=erasure_fence,
    )


def build_local_conversation_runtime(
    config: dict[str, Any],
    *,
    provider_factory: Callable[..., Any] = create_provider,
    store_factory: Callable[[dict[str, Any]], Any] | None = None,
    owner_id_factory: Callable[[], str] | None = None,
    memory_service_factory: Callable[[dict[str, Any], str], OwnerMemoryService] | None = None,
) -> LocalConversationRuntime:
    """Build the installed CLI's persistent chat service with fail-closed tools."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary.")
    # Validate all caller-controlled runtime settings before constructing a
    # provider or touching persistent identity/storage resources.
    max_turns = config.get("max_agent_steps", 8)
    if type(max_turns) is not int or not 1 <= max_turns <= 100:
        raise ValueError("max_agent_steps must be an integer from 1 to 100.")
    owner_id = (
        owner_id_factory() if owner_id_factory is not None
        else load_or_create_local_owner_id(config.get("workspace"))
    )
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
        raise ValueError("local owner identity is invalid.")

    if memory_service_factory is not None and not callable(memory_service_factory):
        raise TypeError("memory_service_factory must be callable.")
    memory_service = (
        memory_service_factory(config, owner_id)
        if memory_service_factory is not None
        else build_local_memory_service(config, owner_id)
    )
    if not isinstance(memory_service, OwnerMemoryService):
        raise TypeError("memory_service_factory must return an OwnerMemoryService.")

    provider = None
    try:
        provider = provider_factory(config)
        model = ProviderAgentAdapter(provider)
        tool_runtime = GuardedToolRuntime({}, _DenyAllLocalTools())
        protocol = StructuredToolProtocol(tool_runtime)
        agent_loop = AgentExecutionLoop(
            model,
            protocol,
            stream_model=(
                model.stream_model
                if callable(getattr(provider, "generate_chat_stream", None)) else None
            ),
            max_model_turns=max_turns,
        )
    except BaseException as startup_error:
        resources = (memory_service,) if provider is None else (memory_service, provider)
        try:
            ResourceLifecycle(resources).close()
        except Exception as cleanup_error:
            raise startup_error from cleanup_error
        raise
    return build_conversation_application_runtime(
        config, agent_loop=agent_loop, owner_id=owner_id,
        memory_for_owner=memory_service.context_for_owner,
        owned_resources=(memory_service, provider),
        **({"store_factory": store_factory} if store_factory is not None else {}),
    )
