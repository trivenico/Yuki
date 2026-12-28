"""Consent-gated companion memory facade.

The store is inert by default. Nothing is persisted from conversation automatically:
callers must explicitly enable memory and explicitly submit a fact to remember.
Disabling memory prevents future writes but does not silently erase existing data.
"""
from __future__ import annotations

import os
import re
from threading import RLock
from contextlib import contextmanager, nullcontext

from companion.memory import MemoryStore


class MemoryConsentError(RuntimeError):
    """Raised when a caller tries to write without explicit memory consent."""


class CompanionMemory:
    """Explicit user-controlled access to Yuki's local companion memory."""

    def __init__(self, store: MemoryStore | None = None, *, owner_id: str | None = None, erasure_fence=None) -> None:
        if store is not None and not isinstance(store, MemoryStore):
            raise TypeError("store must be a MemoryStore instance.")
        if store is not None:
            self._store = store
        elif os.environ.get("YUKI_MEMORY_ENCRYPTION", "").strip().lower() in {"1", "true", "yes", "on"}:
            from companion.secure_memory import EncryptedMemoryStore
            self._store = EncryptedMemoryStore(os.environ.get("YUKI_MEMORY_PATH", "yuki_memory.enc.json"))
        else:
            self._store = MemoryStore(os.environ.get("YUKI_MEMORY_PATH", "yuki_memory.json"))
        if erasure_fence is not None:
            if not isinstance(owner_id, str) or not owner_id.strip():
                raise TypeError("owner_id is required when an erasure fence is configured.")
            required = ("owner_read_guard", "owner_write_guard", "owner_cleanup_guard")
            if not all(callable(getattr(erasure_fence, name, None)) for name in required):
                raise TypeError("erasure_fence must provide owner read, write and cleanup guards.")
        self._owner_id = owner_id.strip() if isinstance(owner_id, str) else None
        self._erasure_fence = erasure_fence
        self._lock = RLock()
        self._enabled = False
        self._context_enabled = False
        self._invalidated = False

    def _owner_guard(self, operation: str):
        if self._erasure_fence is None:
            return nullcontext()
        if operation not in {"read", "write", "cleanup"}:
            raise ValueError("invalid_owner_memory_guard_operation")
        return getattr(self._erasure_fence, "owner_" + operation + "_guard")(owner_id=self._owner_id)

    def _require_open(self) -> None:
        if self._invalidated:
            raise RuntimeError("This memory facade was invalidated when its authenticated session ended.")

    @property
    def enabled(self) -> bool:
        """Consent is session-scoped; it is never inferred from stored entries."""
        with self._lock:
            return self._enabled and not self._invalidated

    @property
    def context_enabled(self) -> bool:
        """Whether saved entries may be included in this session's model context."""
        with self._lock:
            return self._context_enabled and not self._invalidated

    def enable(self) -> None:
        """Enable explicit remember operations for this running application session."""
        with self._lock:
            self._require_open()
            with self._owner_guard("write"):
                self._enabled = True

    def disable(self) -> None:
        """Stop future writes and context use without deleting existing saved memories."""
        with self._lock:
            self._enabled = False
            self._context_enabled = False

    def enable_context(self) -> None:
        """Explicitly allow saved notes to be considered in this session's chat context."""
        with self._lock:
            self._require_open()
            with self._owner_guard("read"):
                self._context_enabled = True

    def disable_context(self) -> None:
        """Stop adding saved notes to chat context for this session."""
        with self._lock:
            self._context_enabled = False

    @contextmanager
    def context_guard(self):
        """Authorize one in-flight context use without holding the database lock.

        The facade lock serializes session consent changes with prompt dispatch.
        The durable erasure guard is held only for the tombstone check, never
        across provider/network work. A tombstone committed after this check
        fences subsequent requests while allowing this already-authorized
        in-flight request to finish.
        """
        with self._lock:
            self._require_open()
            allowed = self._context_enabled
            if allowed:
                with self._owner_guard("read"):
                    pass
            yield bool(allowed and not self._invalidated)

    def invalidate(self) -> None:
        """Permanently revoke this facade when its authenticated account session ends."""
        with self._lock:
            if self._invalidated:
                return
            self.disable()
            self._invalidated = True

    def context_entries(self, *, query: str = "", limit: int = 10) -> list[dict]:
        """Return bounded, relevance-ranked notes only after session-scoped consent."""
        with self._lock:
            self._require_open()
            if not self._context_enabled:
                return []
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
                raise ValueError("context limit must be between 1 and 10.")
            if not isinstance(query, str) or len(query) > 4000:
                raise ValueError("memory retrieval query must be a string up to 4000 characters.")
            with self._owner_guard("read"):
                entries = self._store.list(limit=200)
            tokens = {token.casefold() for token in re.findall(r"[^\W_]{2,}", query, flags=re.UNICODE)}
            if not tokens:
                return entries[-limit:]
            ranked = []
            for index, entry in enumerate(entries):
                text_tokens = {token.casefold() for token in re.findall(r"[^\W_]{2,}", entry.get("text", ""), flags=re.UNICODE)}
                overlap = len(tokens.intersection(text_tokens))
                if overlap:
                    ranked.append((overlap, index, entry))
            ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return [entry for _, _, entry in ranked[:limit]]

    def export_key_for_encrypted_backup(
        self, profile_id: str, *, actor_id: str | None = None,
    ) -> bytes:
        """Export only through the encrypted-memory backend for an explicit backup operation."""
        with self._lock:
            self._require_open()
            from companion.secure_memory import EncryptedMemoryStore
            if not isinstance(self._store, EncryptedMemoryStore):
                raise RuntimeError("Portable encrypted-memory backup requires the encrypted desktop memory backend.")
            with self._owner_guard("read"):
                return self._store.export_key_for_encrypted_backup(profile_id, actor_id=actor_id)

    def remember(self, text: str, *, category: str = "note") -> dict:
        with self._lock:
            self._require_open()
            if not self._enabled:
                raise MemoryConsentError(
                    "Memory is off. Explicitly enable memory before saving anything."
                )
            with self._owner_guard("write"):
                return self._store.add(text, category=category)

    def list_memories(self, *, limit: int = 50) -> list[dict]:
        """List saved entries; reading does not require write consent."""
        with self._lock:
            self._require_open()
            with self._owner_guard("read"):
                return self._store.list(limit=limit)

    def forget(self, memory_id: str) -> bool:
        """Delete one saved entry at the user's explicit request."""
        with self._lock:
            self._require_open()
            with self._owner_guard("cleanup"):
                return self._store.delete(memory_id)

    def erase_encryption_key(self) -> bool:
        """Cryptographically erase this encrypted memory's OS-keyring key."""
        with self._lock:
            self._require_open()
            from companion.secure_memory import EncryptedMemoryStore
            if not isinstance(self._store, EncryptedMemoryStore):
                raise RuntimeError("Cryptographic key erasure requires the encrypted desktop memory backend.")
            with self._owner_guard("cleanup"):
                return self._store.destroy_encryption_key()

    def clear(self) -> int:
        """Delete all saved entries; callers must obtain explicit user confirmation."""
        with self._lock:
            self._require_open()
            with self._owner_guard("cleanup"):
                return self._store.clear()
