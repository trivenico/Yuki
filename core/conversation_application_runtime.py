"""Shared composition and lifecycle for Yuki conversation surfaces.

The API and installed CLI use this runtime so persistence, conversation-service
construction, owner scoping and shutdown semantics do not diverge.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store_factory import create_conversation_store
from core.resource_lifecycle import ResourceLifecycle


@dataclass
class ConversationApplicationRuntime:
    """Own one conversation service, its store, and its optional local owner scope."""

    conversations: ConversationService
    store: Any
    owner_id: str | None = None
    owned_resources: tuple[Any, ...] = ()
    _lifecycle: ResourceLifecycle = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # Resources are listed in construction order; persistence is created
        # last and therefore closes first. Successful closes remain retryable.
        self._lifecycle = ResourceLifecycle((*self.owned_resources, self.store))

    @property
    def closed(self) -> bool:
        """Expose lifecycle state without allowing callers to mutate it."""
        return self._lifecycle.closed

    def close(self) -> None:
        """Close persistence exactly once, retaining failed cleanup for retry."""
        self._lifecycle.close()


def build_conversation_application_runtime(
    config: dict[str, Any],
    *,
    agent_loop: AgentExecutionLoop,
    owner_id: str | None = None,
    store_factory: Callable[[dict[str, Any]], Any] = create_conversation_store,
    agent_loop_for_owner: Callable[[str], AgentExecutionLoop] | None = None,
    memory_for_owner: Callable[[str], Any] | None = None,
    owned_resources: Iterable[Any] = (),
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
    if memory_for_owner is not None and not callable(memory_for_owner):
        raise TypeError("memory_for_owner must be callable.")
    if isinstance(owned_resources, (str, bytes)):
        raise TypeError("owned_resources must be an iterable of closeable resources.")
    try:
        owned_resources = tuple(owned_resources)
    except TypeError as exc:
        raise TypeError("owned_resources must be an iterable of closeable resources.") from exc
    if any(resource is None for resource in owned_resources):
        raise TypeError("owned_resources cannot contain None.")
    if owner_id is not None and (
        not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128
    ):
        raise ValueError("owner_id must be non-empty text of at most 128 characters.")
    try:
        store = store_factory(config)
    except BaseException as startup_error:
        try:
            ResourceLifecycle(owned_resources).close()
        except Exception as cleanup_error:
            raise startup_error from cleanup_error
        raise
    try:
        conversations = ConversationService(
            store, agent_loop, agent_loop_for_owner=agent_loop_for_owner,
            memory_for_owner=memory_for_owner,
        )
        return ConversationApplicationRuntime(
            conversations=conversations, store=store, owner_id=owner_id,
            owned_resources=owned_resources,
        )
    except BaseException as startup_error:
        try:
            ResourceLifecycle((*owned_resources, store)).close()
        except Exception as cleanup_error:
            # Preserve the startup failure as the primary exception while
            # retaining the cleanup failure in its explicit exception chain.
            raise startup_error from cleanup_error
        raise
