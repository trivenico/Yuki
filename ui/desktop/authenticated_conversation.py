"""Bind the shared desktop conversation adapter to a live authenticated session.

Authentication remains owned by the desktop session manager. This wrapper
rechecks that session at every operation and never accepts an owner ID from UI
input. Runtime shutdown remains the responsibility of the application lifecycle.
"""
from __future__ import annotations

from threading import Condition, RLock
from typing import Any, Callable

from ui.desktop.conversation_adapter import DesktopConversationAdapter


class AuthenticatedDesktopConversation:
    """Session-checked facade for one authenticated desktop account."""

    def __init__(self, application: Any, *, identity: Any, sessions: Any, memory: Any = None) -> None:
        actor_id = getattr(identity, "actor_id", None)
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 128:
            raise ValueError("identity must contain a valid authenticated actor_id.")
        if not callable(getattr(sessions, "current_identity", None)):
            raise TypeError("sessions must provide current_identity().")
        if sessions.current_identity() != identity:
            raise PermissionError("The desktop session is no longer authenticated.")
        self._identity = identity
        self._sessions = sessions
        self._memory = memory
        self._invalidated = False
        self._lifecycle = Condition(RLock())
        self._active_sends = 0
        self._conversation = DesktopConversationAdapter(
            application, owner_id=actor_id, memory=memory,
        )

    @property
    def conversation_id(self) -> str | None:
        self._require_live_session()
        return self._conversation.conversation_id

    def _require_live_session(self) -> str:
        if self._invalidated or self._sessions.current_identity() != self._identity:
            raise PermissionError("The desktop session expired. Sign in again.")
        return self._identity.actor_id

    def start_new_conversation(self, *, title: str = "New conversation") -> dict[str, Any]:
        self._require_live_session()
        return self._conversation.start_new_conversation(title=title)

    def select_conversation(self, conversation_id: str) -> dict[str, Any]:
        self._require_live_session()
        return self._conversation.select_conversation(conversation_id)

    def list_conversations(self, *, limit: int = 50) -> list[dict[str, Any]]:
        self._require_live_session()
        return self._conversation.list_conversations(limit=limit)

    def history(self, *, limit: int = 100) -> list[dict[str, Any]]:
        self._require_live_session()
        return self._conversation.history(limit=limit)

    def send(
        self,
        message: str,
        *,
        request_id: str | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        on_text_delta: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        with self._lifecycle:
            self._require_live_session()
            self._active_sends += 1

        def guarded_delta(delta: str) -> None:
            self._require_live_session()
            if on_text_delta is not None:
                on_text_delta(delta)

        def guarded_cancel() -> bool:
            # The agent loop polls cancellation between model/stream events.
            # Session revocation therefore stops cooperative work promptly;
            # the post-turn check below remains the final response-release gate.
            try:
                self._require_live_session()
            except Exception:
                return True
            return bool(cancellation_requested()) if cancellation_requested is not None else False

        try:
            result = self._conversation.send(
                message,
                request_id=request_id,
                cancellation_requested=guarded_cancel,
                on_text_delta=guarded_delta if on_text_delta is not None else None,
            )
            # Do not return a completed response to a desktop surface whose
            # authenticated session was revoked while inference was in progress.
            self._require_live_session()
            return result
        finally:
            with self._lifecycle:
                self._active_sends -= 1
                self._lifecycle.notify_all()

    def memory_enabled(self) -> bool:
        """Report write consent only while the authenticated session remains live."""
        self._require_live_session()
        if self._memory is None:
            return False
        enabled = getattr(self._memory, "enabled", False)
        if type(enabled) is not bool:
            raise RuntimeError("The configured memory consent state is invalid.")
        return enabled

    def set_memory_enabled(self, enabled: bool) -> None:
        """Enable or revoke explicit memory writes for this authenticated session."""
        self._require_live_session()
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean.")
        if self._memory is None:
            if enabled:
                raise RuntimeError("No encrypted desktop memory store is configured.")
            return
        operation = getattr(self._memory, "enable" if enabled else "disable", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support consent controls.")
        operation()

    def list_memories(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """List saved entries for the authenticated owner."""
        self._require_live_session()
        if self._memory is None:
            return []
        operation = getattr(self._memory, "list_memories", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support listing.")
        return operation(limit=limit)

    def remember_memory(self, text: str, *, category: str = "note") -> dict[str, Any]:
        """Persist an explicitly supplied memory only after write consent."""
        self._require_live_session()
        if self._memory is None:
            raise RuntimeError("No encrypted desktop memory store is configured.")
        operation = getattr(self._memory, "remember", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support writes.")
        return operation(text, category=category)

    def correct_memory(self, memory_id: str, text: str, *, category: str = "note") -> dict[str, Any] | None:
        """Correct one memory; the underlying facade enforces write consent."""
        self._require_live_session()
        if self._memory is None:
            raise RuntimeError("No encrypted desktop memory store is configured.")
        operation = getattr(self._memory, "correct", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support correction.")
        return operation(memory_id, text, category=category)

    def forget_memory(self, memory_id: str) -> bool:
        """Delete one entry only through an explicit user-initiated call."""
        self._require_live_session()
        if self._memory is None:
            return False
        operation = getattr(self._memory, "forget", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support deletion.")
        return operation(memory_id)

    def memory_review_candidates(self, *, limit: int = 100) -> dict[str, list[dict[str, Any]]]:
        """List bounded review suggestions for this authenticated desktop owner."""
        self._require_live_session()
        if self._memory is None:
            return {"duplicates": [], "contradictions": []}
        operation = getattr(self._memory, "review_candidates", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support review candidates.")
        return operation(limit=limit)

    def inspect_memory_pair(self, left_id: str, right_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Read original candidate entries for owner inspection; no mutation occurs."""
        self._require_live_session()
        if self._memory is None:
            return None
        operation = getattr(self._memory, "inspect_pair", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support candidate inspection.")
        return operation(left_id, right_id)

    def export_memory(self) -> bytes:
        """Export the authenticated owner's bounded, versioned memory document."""
        self._require_live_session()
        if self._memory is None:
            raise RuntimeError("No encrypted desktop memory store is configured.")
        operation = getattr(self._memory, "export_json", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support export.")
        return operation()

    def clear_memories(self, *, confirmed: bool = False) -> int:
        """Delete every saved entry only after an explicit confirmation."""
        self._require_live_session()
        if confirmed is not True:
            raise PermissionError("Explicit confirmation is required to delete all memories.")
        if self._memory is None:
            return 0
        operation = getattr(self._memory, "clear", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support full deletion.")
        return operation()

    def set_memory_context_enabled(self, enabled: bool) -> None:
        """Apply explicit, session-scoped consent to memory retrieval."""
        self._require_live_session()
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean.")
        if self._memory is None:
            if enabled:
                raise RuntimeError("No encrypted desktop memory store is configured.")
            return
        operation = (
            getattr(self._memory, "enable_context", None)
            if enabled else getattr(self._memory, "disable_context", None)
        )
        if not callable(operation):
            raise RuntimeError("The configured memory facade does not support consent controls.")
        operation()

    def memory_context_enabled(self) -> bool:
        """Report consent only while the authenticated session remains live."""
        self._require_live_session()
        if self._memory is None:
            return False
        enabled = getattr(self._memory, "context_enabled", False)
        if type(enabled) is not bool:
            raise RuntimeError("The configured memory consent state is invalid.")
        return enabled

    def disable_memory_context(self) -> None:
        """Fail-safe local revocation, usable during logout after session revocation."""
        if self._memory is None:
            return
        operation = getattr(self._memory, "disable_context", None)
        if not callable(operation):
            raise RuntimeError("The configured memory facade cannot revoke context consent.")
        operation()

    def invalidate(self) -> None:
        """Discard local session state and revoke memory context during logout."""
        # Close the authorization gate first, then wait for active sends to
        # observe cancellation and finish before the owning session closes the
        # SQLite runtime. This prevents teardown racing an in-flight DB commit.
        with self._lifecycle:
            if self._invalidated:
                return
            self._invalidated = True
            while self._active_sends:
                self._lifecycle.wait()
        errors = []
        try:
            disable = getattr(self._memory, "disable", None) if self._memory is not None else None
            if callable(disable):
                disable()
            else:
                self.disable_memory_context()
        except Exception as exc:
            errors.append(exc)
        try:
            self._conversation.clear_selection()
        except Exception as exc:
            errors.append(exc)
        if errors:
            raise RuntimeError(
                "Desktop session invalidation could not complete every cleanup step."
            ) from errors[0]

    def clear_selection(self) -> None:
        self._require_live_session()
        self._conversation.clear_selection()
