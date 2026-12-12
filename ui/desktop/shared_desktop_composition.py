"""Composition seam for the desktop's shared chat and legacy specialist services.

The caller continues to own the provider and specialist service lifecycle. The
returned bridge owns only the authenticated conversation session and delegates
specialist/task/backup operations to the existing authenticated controller.
"""
from __future__ import annotations

from typing import Any, Callable

from core.conversation_store_factory import create_conversation_store
from ui.desktop.shared_chat_controller import SharedDesktopChatController
from ui.desktop.shared_conversation_session import (
    build_authenticated_desktop_conversation,
)
from ui.desktop.shared_desktop_controller import SharedDesktopControllerBridge


class _LogoutCleanupResource:
    """Retain a logout-only cleanup action for the outer retry lifecycle."""

    def __init__(self, controller: Any) -> None:
        self.controller = controller

    def close(self) -> None:
        self.controller.logout()


def build_shared_desktop_controller(
    config: dict[str, Any],
    *,
    provider: Any,
    identity: Any,
    sessions: Any,
    specialist_controller: Any,
    memory: Any = None,
    store_factory: Callable[[dict[str, Any]], Any] = create_conversation_store,
    semantic_verifier: Callable[..., Any] | None = None,
) -> SharedDesktopControllerBridge:
    """Build a desktop controller with durable chat and preserved specialist APIs.

    Authentication is verified by build_authenticated_desktop_conversation.
    Provider shutdown remains with the outer process lifecycle; the returned
    bridge closes the conversation store/facade and logs out the specialist
    controller exactly once. Register the provider only once with the outer
    lifecycle and do not separately register the returned conversation runtime.
    """
    conversation_session = None
    try:
        conversation_session = build_authenticated_desktop_conversation(
            config,
            provider=provider,
            identity=identity,
            sessions=sessions,
            memory=memory,
            store_factory=store_factory,
            semantic_verifier=semantic_verifier,
        )
        chat = SharedDesktopChatController(conversation_session)
        return SharedDesktopControllerBridge(chat, specialist_controller)
    except Exception as composition_error:
        # A failed chat composition must not leave authenticated state alive.
        # Retain failed cleanup handles on the original exception so the desktop
        # window can retry them during its normal shutdown path.
        cleanup_failures = []
        if conversation_session is not None:
            try:
                conversation_session.close()
            except Exception:
                cleanup_failures.append(conversation_session)
        try:
            specialist_controller.logout()
        except Exception:
            cleanup_failures.append(_LogoutCleanupResource(specialist_controller))
        if cleanup_failures:
            existing = tuple(getattr(composition_error, "yuki_cleanup_failures", ()))
            composition_error.yuki_cleanup_failures = existing + tuple(cleanup_failures)
        raise
