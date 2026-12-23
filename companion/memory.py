"""Small local memory store with bounded entries and explicit deletion.

Memory is opt-in at the call site. No network, embeddings, or model training occur.
"""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Callable
from uuid import uuid4

from core.json_file_store import atomic_write_json, file_lock


class MemoryStore:
    MAX_ENTRIES = 2000
    MAX_TEXT = 4000

    def __init__(self, path: str | Path = "yuki_memory.json"):
        self.path = Path(path).expanduser().resolve()
        self._lock = RLock()

    def _load(self) -> list[dict]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Memory file is unreadable; no data was overwritten.") from exc
        if not isinstance(raw, list) or len(raw) > self.MAX_ENTRIES:
            raise RuntimeError("Memory file has an invalid structure or exceeds limits.")
        for item in raw:
            if not isinstance(item, dict) or not all(k in item for k in ("id", "created_at", "text")):
                raise RuntimeError("Memory file contains an invalid entry.")
        return raw

    def _save(self, entries: list[dict]) -> None:
        atomic_write_json(self.path, entries[-self.MAX_ENTRIES:])

    def add(self, text: str, *, category: str = "note") -> dict:
        if not isinstance(text, str) or not text.strip() or len(text) > self.MAX_TEXT:
            raise ValueError(f"Memory text must be 1-{self.MAX_TEXT} characters.")
        if category not in {"note", "preference", "lesson"}:
            raise ValueError("category must be note, preference, or lesson.")
        with self._lock, file_lock(self.path):
            entries = self._load()
            item = {"id": uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
                    "category": category, "text": text.strip()}
            entries.append(item)
            self._save(entries)
            return dict(item)

    def list(self, limit: int = 50) -> list[dict]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        with self._lock, file_lock(self.path):
            return [dict(item) for item in self._load()[-limit:]]

    def delete(self, memory_id: str) -> bool:
        if not isinstance(memory_id, str) or not memory_id.strip():
            return False
        with self._lock, file_lock(self.path):
            entries = self._load()
            remaining = [item for item in entries if item["id"] != memory_id]
            if len(remaining) == len(entries):
                return False
            self._save(remaining)
            return True

    def clear(self) -> int:
        """Explicit destructive operation; callers must obtain user approval first."""
        with self._lock, file_lock(self.path):
            entries = self._load()
            self._save([])
            return len(entries)


class MemoryConsentStore:
    """Persist per-owner memory consent with fail-closed, cross-process updates.

    Only SHA-256 owner identifiers are written to disk. Missing entries are
    disabled. This store controls permission to add memories; disabling consent
    does not imply deletion of previously saved entries.
    """

    MAX_OWNERS = 10000

    def __init__(self, path: str | Path):
        requested = Path(path).expanduser()
        if requested.is_symlink():
            raise ValueError("memory_consent_path_must_not_be_symlink")
        self.path = requested.resolve()
        self._lock = RLock()

    @staticmethod
    def _owner_key(owner_id: str) -> str:
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)):
            raise ValueError("memory_consent_owner_invalid")
        return hashlib.sha256(owner_id.strip().encode("utf-8")).hexdigest()

    def _load(self) -> dict[str, bool]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Memory consent file is unreadable; no data was overwritten.") from exc
        if (not isinstance(raw, dict) or len(raw) > self.MAX_OWNERS
                or any(not isinstance(key, str) or len(key) != 64
                       or any(char not in "0123456789abcdef" for char in key)
                       or type(value) is not bool for key, value in raw.items())):
            raise RuntimeError("Memory consent file has an invalid structure.")
        return raw

    def is_enabled(self, owner_id: str) -> bool:
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            return self._load().get(key, False)

    def set_enabled(self, owner_id: str, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("memory_consent_must_be_boolean")
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            consent = self._load()
            if key not in consent and len(consent) >= self.MAX_OWNERS:
                raise RuntimeError("memory_consent_owner_capacity_reached")
            consent[key] = enabled
            atomic_write_json(self.path, consent)


class MemoryContextAdapter:
    """Consent-aware, bounded retrieval adapter for an owner memory store."""

    def __init__(
        self, store: MemoryStore, *, enabled: bool | Callable[[], bool],
        lifecycle_path: str | Path | None = None,
    ):
        if not isinstance(store, MemoryStore):
            raise TypeError("store must be a MemoryStore.")
        if type(enabled) is not bool and not callable(enabled):
            raise TypeError("enabled must be a bool or zero-argument callback.")
        self.store = store
        self._enabled = enabled
        self.lifecycle_path = Path(lifecycle_path) if lifecycle_path is not None else None

    @property
    def enabled(self) -> bool:
        return bool(self._enabled() if callable(self._enabled) else self._enabled)

    def context_entries(self, *, query: str = "", limit: int = 10) -> list[dict]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ValueError("context limit must be between 1 and 10.")
        if not isinstance(query, str) or len(query) > MemoryStore.MAX_TEXT:
            raise ValueError("memory retrieval query must be a string up to 4000 characters.")
        if not self.enabled:
            return []
        tokens = {token.casefold() for token in re.findall(r"[^\W_]{2,}", query, flags=re.UNICODE)}
        # An empty lexical query must not inject unrelated recent memories.
        # Return before touching the store to keep this path bounded and quiet.
        if not tokens:
            return []
        entries = self.store.list(limit=200)
        ranked = []
        for index, entry in enumerate(entries):
            text_tokens = {token.casefold() for token in re.findall(
                r"[^\W_]{2,}", entry.get("text", ""), flags=re.UNICODE
            )}
            overlap = len(tokens.intersection(text_tokens))
            if overlap:
                ranked.append((overlap, index, entry))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        selected = [entry for _, _, entry in ranked[:limit]]
        # Re-check revocation after disk I/O so a concurrent disable does not
        # return context that was selected using a stale consent snapshot.
        return selected if self.enabled else []
