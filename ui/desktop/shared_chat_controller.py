"""Qt-independent bridge for the durable authenticated desktop chat session."""
from __future__ import annotations

from threading import Condition, Event, RLock
from typing import Any, Callable


class SharedDesktopChatController:
    """Small presentation controller backed only by the shared conversation bundle.

    The Qt launcher owns worker threads and marshals emitted deltas to the GUI
    thread. This class deliberately contains no widgets or provider lifecycle.
    """

    def __init__(self, conversation_session: Any) -> None:
        if not callable(getattr(conversation_session, "close", None)):
            raise TypeError("conversation_session must provide close().")
        conversation = getattr(conversation_session, "conversation", None)
        if not callable(getattr(conversation, "send", None)):
            raise TypeError("conversation_session must expose an authenticated conversation.")
        self._session = conversation_session
        self._conversation = conversation
        self._closed = False
        self._lock = RLock()
        self._condition = Condition(self._lock)
        self._active_cancellations: set[Event] = set()
        self._active_operations = 0
        self._session_close_started = False
        self._session_close_complete = False

    def respond(self, message: str, **kwargs: Any) -> str:
        """Compatibility wrapper returning only the answer text."""
        return self.respond_with_metadata(message, **kwargs)["answer"]

    def respond_with_metadata(
        self,
        message: str,
        *,
        request_id: str | None = None,
        cancellation_requested: Callable[[], bool] | None = None,
        on_text_delta: Callable[[str], Any] | None = None,
    ) -> dict[str, Any]:
        """Return the persisted answer and its original verification provenance."""
        cancellation = Event()
        with self._lock:
            self._ensure_open()
            self._active_cancellations.add(cancellation)
            self._active_operations += 1

        def should_cancel() -> bool:
            if cancellation.is_set():
                return True
            if cancellation_requested is None:
                return False
            try:
                return bool(cancellation_requested())
            except Exception:
                return True

        try:
            # Keep the desktop release atomic: a text-only callback would
            # expose answer content before the matching provenance record.
            # The UI receives the answer and verification together below.
            result = self._conversation.send(
                message, request_id=request_id,
                cancellation_requested=should_cancel,
            )
            self._ensure_open()
        finally:
            with self._condition:
                self._active_cancellations.discard(cancellation)
                self._active_operations -= 1
                self._condition.notify_all()
        if not isinstance(result, dict) or result.get("status") != "completed":
            status = result.get("status", "unknown") if isinstance(result, dict) else "invalid"
            raise RuntimeError(f"Yuki conversation did not complete (status: {status}).")
        answer = result.get("answer")
        if not isinstance(answer, str):
            raise RuntimeError("Yuki returned an invalid conversation response.")
        if not answer.strip():
            raise RuntimeError("Yuki returned an empty completed response.")
        verification = result.get("verification")
        required_provenance = {
            "schema", "citation_integrity", "independent_verifier",
            "semantic_entailment", "reason",
        }
        if (
            not isinstance(verification, dict)
            or set(verification) != required_provenance
            or verification.get("schema") != "yuki.verification-provenance.v1"
            or verification.get("citation_integrity") not in {"passed", "failed", "not_run"}
            or verification.get("independent_verifier") not in {
                "accepted", "rejected", "unavailable", "not_run",
            }
            or verification.get("semantic_entailment") != "not_proven"
            or not isinstance(verification.get("reason"), str)
            or not verification["reason"].strip()
        ):
            raise RuntimeError("Yuki returned without valid verification provenance.")
        return {
            "answer": answer,
            "verification": dict(verification),
            "status": result.get("status"),
            "replayed": bool(result.get("replayed", False)),
        }
    def list_conversations(self, *, limit: int = 50) -> list[dict[str, Any]]:
        self._begin_operation()
        try:
            return self._conversation.list_conversations(limit=limit)
        finally:
            self._end_operation()

    def select_conversation(self, conversation_id: str) -> dict[str, Any]:
        self._begin_operation()
        try:
            return self._conversation.select_conversation(conversation_id)
        finally:
            self._end_operation()

    def history(self, *, limit: int = 100) -> list[dict[str, Any]]:
        self._begin_operation()
        try:
            return self._conversation.history(limit=limit)
        finally:
            self._end_operation()

    def set_memory_context(self, enabled: bool) -> None:
        self._begin_operation()
        try:
            self._conversation.set_memory_context_enabled(enabled)
        finally:
            self._end_operation()

    def memory_context_enabled(self) -> bool:
        self._begin_operation()
        try:
            return self._conversation.memory_context_enabled()
        finally:
            self._end_operation()

    def memory_enabled(self) -> bool:
        self._begin_operation()
        try:
            return self._conversation.memory_enabled()
        finally:
            self._end_operation()

    def set_memory_enabled(self, enabled: bool) -> None:
        self._begin_operation()
        try:
            self._conversation.set_memory_enabled(enabled)
        finally:
            self._end_operation()

    def list_memories(self, *, limit: int = 50) -> list[dict[str, Any]]:
        self._begin_operation()
        try:
            return self._conversation.list_memories(limit=limit)
        finally:
            self._end_operation()

    def correct_memory(self, memory_id: str, text: str, *, category: str = "note") -> Any:
        self._begin_operation()
        try:
            return self._conversation.correct_memory(memory_id, text, category=category)
        finally:
            self._end_operation()

    def forget_memory(self, memory_id: str) -> bool:
        self._begin_operation()
        try:
            return self._conversation.forget_memory(memory_id)
        finally:
            self._end_operation()

    def export_memory(self) -> bytes:
        self._begin_operation()
        try:
            return self._conversation.export_memory()
        finally:
            self._end_operation()

    def clear_memories(self, *, confirmed: bool = False) -> int:
        self._begin_operation()
        try:
            return self._conversation.clear_memories(confirmed=confirmed)
        finally:
            self._end_operation()

    def logout(self) -> None:
        """Invalidate the authenticated facade and close its runtime exactly once."""
        with self._condition:
            if self._session_close_complete:
                return
            if not self._closed:
                self._closed = True
                for cancellation in tuple(self._active_cancellations):
                    cancellation.set()
            # Never close the durable store underneath a provider call that may
            # still persist its interrupted-generation state. The active worker
            # observes cancellation and signals this condition in its finally.
            while self._active_operations:
                self._condition.wait()
            while self._session_close_started:
                self._condition.wait()
                if self._session_close_complete:
                    return
            self._session_close_started = True
        try:
            self._session.close()
        except Exception:
            with self._condition:
                self._session_close_started = False
                self._condition.notify_all()
            raise
        with self._condition:
            self._session_close_started = False
            self._session_close_complete = True
            self._condition.notify_all()

    close = logout

    def _begin_operation(self) -> None:
        with self._lock:
            self._ensure_open()
            self._active_operations += 1

    def _end_operation(self) -> None:
        with self._condition:
            self._active_operations -= 1
            self._condition.notify_all()

    def _ensure_open(self) -> None:
        # RLock makes this safe both inside and outside existing critical sections.
        # In particular, a response finishing concurrently with logout must not
        # read the lifecycle flag without synchronization.
        with self._lock:
            if self._closed:
                raise RuntimeError("desktop chat controller is closed.")
