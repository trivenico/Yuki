"""Shared composition and lifecycle for Yuki conversation surfaces.

The API and installed CLI use this runtime so persistence, conversation-service
construction, owner scoping and shutdown semantics do not diverge.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store_factory import create_conversation_store
from core.resource_lifecycle import ResourceLifecycle, ResourceShutdownError, rollback_resources


@dataclass
class ConversationApplicationRuntime:
    """Own one conversation service, its store, and its optional local owner scope."""

    conversations: ConversationService
    store: Any
    owner_id: str | None = None
    owned_resources: tuple[Any, ...] = ()
    _lifecycle: ResourceLifecycle = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # Preserve the established teardown order: close the store first, then
        # owned dependencies in reverse construction order.
        self._lifecycle = ResourceLifecycle((*self.owned_resources, self.store))

    @property
    def closed(self) -> bool:
        """Expose lifecycle state without allowing callers to mutate it."""
        return self._lifecycle.closed

    def close(self) -> None:
        """Close storage and owned dependencies; retain failed resources for retry."""
        try:
            self._lifecycle.close()
        except ResourceShutdownError as exc:
            raise RuntimeError(
                "Conversation runtime shutdown failed; successful cleanup is retained for retry."
            ) from exc


def build_conversation_application_runtime(
    config: dict[str, Any],
    *,
    agent_loop: AgentExecutionLoop,
    owner_id: str | None = None,
    store_factory: Callable[[dict[str, Any]], Any] = create_conversation_store,
    agent_loop_for_owner: Callable[[str], AgentExecutionLoop] | None = None,
    memory_for_owner: Callable[[str], Any] | None = None,
    owned_resources: tuple[Any, ...] = (),
) -> ConversationApplicationRuntime:
    """Compose the common durable conversation core for API, CLI and companion.

    Authentication remains a surface responsibility: API owners are resolved
    from authenticated sessions, while a local CLI may supply its local owner
    scope. This function never authenticates a network caller or grants tools.
    """
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary.")
    if not isinstance(agent_loop, AgentExecutionLoop):
        raise TypeError("agent_loop must be an AgentExecutionLoop.")
    if not callable(store_factory):
        raise TypeError("store_factory must be callable.")
    if owner_id is not None and (
        not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128
    ):
        raise ValueError("owner_id must be non-empty text of at most 128 characters.")
    if not isinstance(owned_resources, (tuple, list)):
        raise TypeError("owned_resources must be a tuple or list")
    if any(resource is None or not callable(getattr(resource, "close", None))
           for resource in owned_resources):
        raise TypeError("each owned resource must expose close()")
    store = None
    try:
        store = store_factory(config)
        conversations = ConversationService(
            store, agent_loop, agent_loop_for_owner=agent_loop_for_owner,
            memory_for_owner=memory_for_owner,
        )
        return ConversationApplicationRuntime(
            conversations=conversations, store=store, owner_id=owner_id,
            owned_resources=tuple(owned_resources),
        )
    except Exception:
        close = getattr(store, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
        for resource in reversed(tuple(owned_resources)):
            close_resource = getattr(resource, "close", None)
            if callable(close_resource):
                try:
                    close_resource()
                except Exception:
                    pass
        raise
