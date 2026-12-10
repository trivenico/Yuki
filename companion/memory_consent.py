"""Consent-gated companion memory facade.

The store is inert by default. Nothing is persisted from conversation automatically:
callers must explicitly enable memory and explicitly submit a fact to remember.
Disabling memory prevents future writes but does not silently erase existing data.
"""
from __future__ import annotations

import json
import os
import re
import threading
from contextlib import contextmanager
from typing import Any, Mapping

from companion.memory import MemoryStore


class MemoryConsentError(RuntimeError):
    """Raised when a caller tries to write without explicit memory consent."""


class MemoryRetrievalIntegrityError(ValueError):
    """Raised when a retrieval provider returns malformed or non-canonical results."""

# Maximum serialized input passed to an optional semantic retrieval plugin.
_RETRIEVER_INPUT_MAX_CHARS = 256_000


def _provider_retrieval_snapshot(entries: list[dict]) -> list[dict] | None:
    """Build a minimal, bounded provider view; None means use local retrieval."""
    snapshot = [
        {
            "id": entry["id"],
            "text": entry.get("text", ""),
            "category": entry.get("category", "note"),
            "created_at": entry.get("created_at"),
        }
        for entry in entries
    ]
    serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    if len(serialized) > _RETRIEVER_INPUT_MAX_CHARS:
        return None
    return snapshot



def _canonical_retrieval_rows(rows: Any, entries: list[dict], limit: int) -> list[dict]:
    """Accept ranking metadata only; return canonical records from the store snapshot."""
    if not isinstance(rows, list) or len(rows) > limit:
        raise MemoryRetrievalIntegrityError("retriever returned an invalid result collection.")
    canonical = {entry["id"]: entry for entry in entries}
    seen: set[str] = set()
    selected: list[dict] = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise MemoryRetrievalIntegrityError("retriever returned a malformed result.")
        memory_id = row.get("id")
        if (
            not isinstance(memory_id, str) or not memory_id
            or memory_id != memory_id.strip() or len(memory_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in memory_id)
            or memory_id not in canonical or memory_id in seen
        ):
            raise MemoryRetrievalIntegrityError("retriever returned an unknown or ambiguous memory identifier.")
        seen.add(memory_id)
        # Never trust retriever-supplied text or metadata, even when its ID is valid.
        selected.append(dict(canonical[memory_id]))
    return selected


def _active_context_snapshot(entries: list[dict], *, now) -> list[dict]:
    """Exclude expired, archived, and superseded records before ranking.

    The returned records are copied from the canonical store snapshot; retrieval
    plugins can rank these records but cannot reintroduce excluded IDs.
    """
    from datetime import datetime, timezone

    if not isinstance(entries, list):
        raise ValueError("memory store returned an invalid snapshot.")
    current = now.astimezone(timezone.utc)
    ids = {entry.get("id") for entry in entries if isinstance(entry, Mapping)}
    predecessors = {
        entry.get("supersedes") for entry in entries
        if isinstance(entry, Mapping) and entry.get("supersedes") in ids
    }
    active = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ValueError("memory store returned a malformed record.")
        archived = entry.get("archived", False)
        if type(archived) is not bool:
            raise ValueError("memory archive metadata must be boolean.")
        archived_at = entry.get("archived_at")
        if archived_at is not None:
            if not isinstance(archived_at, str) or not archived_at.strip() or len(archived_at) > 64:
                raise ValueError("memory archive timestamp is invalid.")
            try:
                parsed_archive = datetime.fromisoformat(archived_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("memory archive timestamp is invalid.") from exc
            if parsed_archive.tzinfo is None or parsed_archive.utcoffset() is None:
                raise ValueError("memory archive timestamp must include a timezone.")
        if archived or archived_at is not None:
            continue
        if entry.get("id") in predecessors or entry.get("superseded_by") is not None:
            continue
        expiry = MemoryStore._parse_expiry(entry.get("expires_at"))
        if expiry is not None and expiry <= current:
            continue
        active.append(dict(entry))
    return active


class CompanionMemory:
    """Explicit user-controlled access to Yuki's local companion memory."""

    def __init__(self, store: MemoryStore | None = None, *, retriever: Any | None = None, owner_id: str | None = None) -> None:
        """Inject an optional synchronous retriever; its lifecycle remains caller-owned.

        Providers must enforce their own network/compute deadlines. This facade does
        not create worker threads to time out arbitrary synchronous plugin code:
        abandoned threads could continue reading memory after consent revocation.
        """
        if owner_id is not None and (
            not isinstance(owner_id, str) or not owner_id
            or owner_id != owner_id.strip() or len(owner_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)
        ):
            raise ValueError("owner_id must be canonical non-empty bounded authenticated identity text.")
        self._owner_id = owner_id
        if store is not None and not isinstance(store, MemoryStore):
            raise TypeError("store must be a MemoryStore instance.")
        if store is not None:
            self._store = store
        elif os.environ.get("YUKI_MEMORY_ENCRYPTION", "").strip().lower() in {"1", "true", "yes", "on"}:
            from companion.secure_memory import EncryptedMemoryStore
            self._store = EncryptedMemoryStore(os.environ.get("YUKI_MEMORY_PATH", "yuki_memory.enc.json"))
        else:
            self._store = MemoryStore(os.environ.get("YUKI_MEMORY_PATH", "yuki_memory.json"))
        if retriever is not None and not callable(getattr(retriever, "search", None)):
            raise TypeError("retriever must expose search().")
        self._retriever = retriever
        self._enabled = False
        self._context_enabled = False
        self._context_revision = 0
        self._consent_lock = threading.RLock()

    @property
    def owner_id(self) -> str | None:
        """Authenticated owner binding, when supplied by an owner-scoped factory."""
        return self._owner_id

    @property
    def enabled(self) -> bool:
        """Consent is session-scoped; it is never inferred from stored entries."""
        return self._enabled

    @property
    def context_enabled(self) -> bool:
        """Whether saved entries may be included in this session's model context."""
        return self._context_enabled

    @property
    def context_revision(self) -> int:
        """Monotonic consent revision used to detect revocation during prompt assembly."""
        with self._consent_lock:
            return self._context_revision

    def context_consent_is_current(self, revision: int) -> bool:
        """Return false when context consent changed after a caller captured it."""
        if isinstance(revision, bool) or not isinstance(revision, int):
            return False
        with self._consent_lock:
            return self._context_enabled and self._context_revision == revision

    @contextmanager
    def context_consent_guard(self, revision: int):
        """Hold the consent lock while a provider request is synchronously initiated.

        Revocation waits for an already-authorized dispatch to leave this guard.
        Once disable_context()/disable() returns, no later guarded dispatch using
        this revision can begin. This cannot recall a request already sent.
        """
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise MemoryConsentError("Persistent-memory context consent revision is invalid.")
        with self._consent_lock:
            if not self._context_enabled or self._context_revision != revision:
                raise MemoryConsentError(
                    "Persistent-memory context consent changed before model dispatch."
                )
            yield

    def enable(self) -> None:
        """Enable explicit remember operations for this running application session."""
        with self._consent_lock:
            self._enabled = True

    def disable(self) -> None:
        """Stop future writes and context use without deleting existing saved memories."""
        with self._consent_lock:
            self._enabled = False
            self._context_enabled = False
            self._context_revision += 1

    def enable_context(self) -> None:
        """Explicitly allow saved notes to be considered in this session's chat context."""
        with self._consent_lock:
            self._context_enabled = True
            self._context_revision += 1

    def disable_context(self) -> None:
        """Stop adding saved notes to chat context for this session."""
        with self._consent_lock:
            self._context_enabled = False
            self._context_revision += 1

    def context_entries(self, *, query: str = "", limit: int = 10) -> list[dict]:
        """Return notes while holding the consent lock through retrieval.

        Revocation cannot complete while an in-flight retrieval can still return
        consented content to its caller.
        """
        with self._consent_lock:
            if not self._context_enabled:
                return []
            return self._context_entries_locked(query=query, limit=limit)

    def _context_entries_locked(self, *, query: str, limit: int) -> list[dict]:
        """Retrieve a bounded snapshot; caller must hold _consent_lock."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ValueError("context limit must be between 1 and 10.")
        if not isinstance(query, str) or len(query) > 4000:
            raise ValueError("memory retrieval query must be a string up to 4000 characters.")
        from datetime import datetime, timezone
        entries = _active_context_snapshot(
            self._store.list(limit=200), now=datetime.now(timezone.utc),
        )
        if not query.strip():
            return entries[-limit:]
        if self._retriever is not None:
            provider_entries = None
            try:
                # Expose only retrieval-relevant fields and enforce a serialized
                # budget before crossing the optional provider boundary.
                provider_entries = _provider_retrieval_snapshot(entries)
                if provider_entries is None:
                    rows = None
                else:
                    rows = self._retriever.search(
                        query, entries=provider_entries, limit=limit,
                    )
            except Exception:
                # Provider availability failures may use the bounded local fallback.
                rows = None
            else:
                if provider_entries is not None:
                    # Invalid provider output is an integrity failure, not an availability
                    # failure; surface it rather than silently changing retrieval semantics.
                    return _canonical_retrieval_rows(rows, entries, limit)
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

    def retrieve_entries(self, *, query: str = "", limit: int = 10) -> list[dict]:
        """Perform a bounded one-time recall after an explicit owner request.

        Unlike context_entries(), this does not enable ongoing model-context
        access. The caller must invoke it only for an authenticated owner's
        explicit recall request.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ValueError("retrieval limit must be between 1 and 10.")
        if not isinstance(query, str) or len(query) > 4000:
            raise ValueError("memory retrieval query must be a string up to 4000 characters.")
        from datetime import datetime, timezone
        entries = _active_context_snapshot(
            self._store.list(limit=200), now=datetime.now(timezone.utc),
        )
        if not query.strip():
            return entries[-limit:]
        if self._retriever is not None:
            provider_entries = None
            try:
                # Minimize provider data and bound serialized input independently
                # of the canonical snapshot used for result materialization.
                provider_entries = _provider_retrieval_snapshot(entries)
                if provider_entries is None:
                    rows = None
                else:
                    rows = self._retriever.search(
                        query, entries=provider_entries, limit=limit,
                    )
            except Exception:
                # Transport/provider failures may fall back to deterministic lexical search.
                rows = None
            else:
                if provider_entries is not None:
                    # Malformed IDs, duplicates, and invalid result shapes fail closed.
                    return _canonical_retrieval_rows(rows, entries, limit)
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

    def export_key_for_encrypted_backup(self, profile_id: str) -> bytes:
        """Export only through the encrypted-memory backend for an explicit backup operation."""
        from companion.secure_memory import EncryptedMemoryStore
        if not isinstance(self._store, EncryptedMemoryStore):
            raise RuntimeError("Portable encrypted-memory backup requires the encrypted desktop memory backend.")
        return self._store.export_key_for_encrypted_backup(profile_id)

    def remember(
        self, text: str, *, category: str = "note",
        importance: float = 0.5, expires_at: str | None = None,
        confidence: float | None = None,
        claim_key: str | None = None, claim_value: str | None = None,
    ) -> dict:
        # Serialize consent revocation with the complete durable write. Once
        # disable() returns, no write that observed the prior consent state can
        # still be in flight or commit afterward.
        with self._consent_lock:
            if not self._enabled:
                raise MemoryConsentError(
                    "Memory is off. Explicitly enable memory before saving anything."
                )
            return self._store.add(
                text, category=category, importance=importance,
                expires_at=expires_at, confidence=confidence,
                claim_key=claim_key, claim_value=claim_value,
            )

    def list_memories(self, *, limit: int = 50) -> list[dict]:
        """List saved entries; reading does not require write consent."""
        return self._store.list(limit=limit)

    def get_retention_policy(self) -> dict:
        """Read category defaults; encrypted storage is required for owner policy."""
        from companion.secure_memory import EncryptedMemoryStore
        if not isinstance(self._store, EncryptedMemoryStore):
            raise RuntimeError("Owner retention profiles require encrypted memory storage.")
        return self._store.get_retention_policy()

    def set_retention_policy(self, category: str, days: int | None) -> dict:
        """Update one category default; does not rewrite existing memory expiry."""
        from companion.secure_memory import EncryptedMemoryStore
        if not isinstance(self._store, EncryptedMemoryStore):
            raise RuntimeError("Owner retention profiles require encrypted memory storage.")
        return self._store.set_retention_policy(category, days)

    def set_retention_pinned(self, memory_id: str, pinned: bool) -> dict | None:
        """Set or clear an explicit owner retention pin."""
        return self._store.set_retention_pinned(memory_id, pinned)

    def delete_expired(self, memory_ids: list[str]) -> dict:
        """Delete selected entries only if they remain expired at deletion time."""
        return self._store.delete_expired(memory_ids)

    def retention_status(self) -> list[dict]:
        """Expose active/expired metadata for owner review; never delete entries."""
        return self._store.retention_status()

    def duplicate_candidates(self, *, threshold: float = 0.85, limit: int = 100) -> list[dict]:
        """Inspect a bounded snapshot and return suggestions without changing stored data."""
        return self._store.duplicate_candidates(threshold=threshold, limit=limit)
    def contradiction_candidates(self, *, min_overlap: float = 0.5, limit: int = 100) -> list[dict]:
        """Inspect related entries for possible conflicts; results are suggestions only."""
        return self._store.contradiction_candidates(min_overlap=min_overlap, limit=limit)

    def review_candidates(self, *, limit: int = 100) -> dict[str, list[dict]]:
        """Return bounded duplicate/conflict suggestions for explicit owner review."""
        result = {
            "duplicates": self._store.duplicate_candidates(limit=limit),
            "contradictions": self._store.contradiction_candidates(limit=limit),
        }
        from companion.secure_memory import EncryptedMemoryStore
        if isinstance(self._store, EncryptedMemoryStore):
            dismissed = self._store.dismissed_review_pairs()
            for key in ("duplicates", "contradictions"):
                result[key] = [
                    candidate for candidate in result[key]
                    if tuple(sorted((candidate["left_id"], candidate["right_id"]))) not in dismissed
                ]
        return result

    def dismiss_review_pair(self, left_id: str, right_id: str) -> bool:
        """Persist a review dismissal only when the owner uses encrypted memory."""
        from companion.secure_memory import EncryptedMemoryStore
        if not isinstance(self._store, EncryptedMemoryStore):
            raise RuntimeError("Durable review dismissal requires encrypted owner memory.")
        return self._store.dismiss_review_pair(left_id, right_id)

    def review_dismissal_history(self, limit: int = 100) -> list[dict]:
        """Read bounded encrypted dismissal history for the authenticated owner."""
        from companion.secure_memory import EncryptedMemoryStore
        if not isinstance(self._store, EncryptedMemoryStore):
            raise RuntimeError("Review history requires encrypted owner memory.")
        return self._store.review_dismissal_history(limit=limit)

    def restore_review_pair(self, left_id: str, right_id: str) -> bool:
        """Restore a dismissed pair to the queue on explicit owner request."""
        from companion.secure_memory import EncryptedMemoryStore
        if not isinstance(self._store, EncryptedMemoryStore):
            raise RuntimeError("Review restoration requires encrypted owner memory.")
        return self._store.restore_review_pair(left_id, right_id)

    def inspect_pair(self, left_id: str, right_id: str) -> tuple[dict, dict] | None:
        """Load both original entries for review without changing either one."""
        if not isinstance(left_id, str) or not isinstance(right_id, str) or left_id == right_id:
            raise ValueError("Two distinct memory IDs are required.")
        left = self._store.get(left_id)
        right = self._store.get(right_id)
        if left is None or right is None:
            return None
        return left, right

    def export_json(self) -> bytes:
        """Export memory entries only (never encryption keys) in a bounded versioned format."""
        entries = self._store.export_all()
        payload = {"schema_version": 1, "memories": entries}
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        if len(encoded) > 2_000_000:
            raise RuntimeError("Memory export exceeds the 2 MB safety limit.")
        return encoded

    def correct(self, memory_id: str, text: str, *, category: str = "note") -> dict | None:
        """Correct an existing saved entry only after memory-write consent is enabled."""
        if not self._enabled:
            raise MemoryConsentError(
                "Memory is off. Explicitly enable memory before correcting saved entries."
            )
        return self._store.update(memory_id, text, category=category)

    def confirm(self, memory_id: str) -> dict | None:
        """Mark an entry owner-confirmed only with explicit write consent."""
        if not self._enabled:
            raise MemoryConsentError(
                "Memory is off. Explicitly enable memory before confirming saved entries."
            )
        return self._store.confirm(memory_id)

    def forget(self, memory_id: str) -> bool:
        """Delete one saved entry at the user's explicit request."""
        return self._store.delete(memory_id)

    def clear(self) -> int:
        """Delete all saved entries; callers must obtain explicit user confirmation."""
        return self._store.clear()
