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
from ui.desktop.authenticated_skill_catalog import AuthenticatedDesktopSkillCatalog


def build_shared_desktop_controller(
    config: dict[str, Any],
    *,
    provider: Any,
    identity: Any,
    sessions: Any,
    specialist_controller: Any,
    memory: Any = None,
    store_factory: Callable[[dict[str, Any]], Any] = create_conversation_store,
    skill_catalog_factory: Callable[..., Any] = AuthenticatedDesktopSkillCatalog,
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
        )
        chat = SharedDesktopChatController(conversation_session)
        skill_catalog = skill_catalog_factory(identity=identity, sessions=sessions)
        return SharedDesktopControllerBridge(chat, specialist_controller, skill_catalog)
    except BaseException as startup_error:
        # A failed composition must revoke both session surfaces. Preserve the
        # original startup exception, but retain failed cleanup handles so the
        # caller can report and retry teardown rather than silently losing them.
        cleanup_failures: list[tuple[Any, BaseException]] = []
        if conversation_session is not None:
            try:
                conversation_session.close()
            except BaseException as cleanup_error:
                cleanup_failures.append((conversation_session, cleanup_error))
        try:
            specialist_controller.logout()
        except BaseException as cleanup_error:
            cleanup_failures.append((specialist_controller, cleanup_error))
        if cleanup_failures:
            startup_error.yuki_cleanup_failures = tuple(cleanup_failures)
            if hasattr(startup_error, "add_note"):
                startup_error.add_note(
                    "Desktop composition cleanup failed for "
                    + str(len(cleanup_failures)) + " resource(s); handles are retained "
                    "in yuki_cleanup_failures for retry."
                )
        raise
