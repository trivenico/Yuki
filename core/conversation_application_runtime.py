"""Shared composition and lifecycle for Yuki conversation surfaces.

The API and installed CLI use this runtime so persistence, conversation-service
construction, owner scoping and shutdown semantics do not diverge.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store_factory import create_conversation_store


@dataclass
class ConversationApplicationRuntime:
    """Own one conversation service, its store, and its optional local owner scope."""

    conversations: ConversationService
    store: Any
    owner_id: str | None = None
    memory_provider: Any = None
    owner_loop_lifecycle: Any = None
    _closed: bool = False

    @property
    def closed(self) -> bool:
        """Expose lifecycle state without allowing callers to mutate it."""
        return self._closed

    def close(self) -> None:
        """Close persistence exactly once; safe for repeated shutdown paths."""
        if self._closed:
            return
        errors: list[Exception] = []
        # Release the owner-memory session facade first so consent is cleared
        # before persistence is closed. The provider object is optional.
        memory_close = getattr(self.memory_provider, "close", None)
        if callable(memory_close):
            try:
                memory_close()
            except Exception as exc:
                errors.append(exc)
        # Owner-loop providers may own per-owner approval stores, audit logs,
        # model clients, and other cached resources. Their lifecycle is explicit.
        owner_close = getattr(self.owner_loop_lifecycle, "close", None)
        if callable(owner_close):
            try:
                owner_close()
            except Exception as exc:
                errors.append(exc)
        store_close = getattr(self.store, "close", None)
        if callable(store_close):
            try:
                store_close()
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise RuntimeError("Conversation application shutdown was incomplete.") from errors[0]
        self._closed = True


def build_conversation_application_runtime(
    config: dict[str, Any],
    *,
    agent_loop: AgentExecutionLoop,
    owner_id: str | None = None,
    store_factory: Callable[[dict[str, Any]], Any] = create_conversation_store,
    agent_loop_for_owner: Callable[[str], AgentExecutionLoop] | None = None,
    memory_for_owner: Callable[[str], Any] | None = None,
    owner_loop_lifecycle: Any = None,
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
    if owner_loop_lifecycle is not None and not callable(getattr(owner_loop_lifecycle, "close", None)):
        raise TypeError("owner_loop_lifecycle must provide close().")
    if owner_id is not None and (
        not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128
    ):
        raise ValueError("owner_id must be non-empty text of at most 128 characters.")
    store = store_factory(config)
    try:
        conversations = ConversationService(store, agent_loop, agent_loop_for_owner=agent_loop_for_owner, memory_for_owner=memory_for_owner)
        return ConversationApplicationRuntime(
            conversations=conversations, store=store, owner_id=owner_id,
            memory_provider=memory_for_owner, owner_loop_lifecycle=owner_loop_lifecycle,
        )
    except Exception:
        close = getattr(store, "close", None)
        if callable(close):
            close()
        raise
