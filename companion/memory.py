"""Small local memory store with bounded entries and explicit deletion.

Memory is opt-in at the call site. No network, embeddings, or model training occur.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Callable
from uuid import uuid4

from core.json_file_store import atomic_write_json, file_lock
from core.secure_local_files import LocalFileTooLargeError, read_bounded_regular_file


class MemoryStore:
    MAX_ENTRIES = 2000
    MAX_TEXT = 4000
    # 2,000 maximum-size notes plus bounded JSON metadata and encoding overhead.
    MAX_FILE_BYTES = 12 * 1024 * 1024

    def __init__(self, path: str | Path = "yuki_memory.json"):
        self.path = Path(path).expanduser().absolute()
        self._lock = RLock()

    def _load(self) -> list[dict]:
        try:
            # Read the opened file handle without following a final symlink or
            # Windows reparse point; validate size and identity while bounded.
            payload = read_bounded_regular_file(
                self.path, max_bytes=self.MAX_FILE_BYTES, missing_ok=True
            )
            if payload is None:
                return []
        except LocalFileTooLargeError as exc:
            raise RuntimeError("Memory file exceeds the maximum supported size.") from exc
        except OSError as exc:
            raise RuntimeError("Memory file is unreadable; no data was overwritten.") from exc
        def reject_duplicate_keys(pairs):
            parsed = {}
            for key, value in pairs:
                if key in parsed:
                    raise ValueError("duplicate JSON object key")
                parsed[key] = value
            return parsed

        def reject_nonstandard_constant(value):
            raise ValueError("non-standard JSON constant")

        try:
            raw = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=reject_duplicate_keys,
                parse_constant=reject_nonstandard_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
            raise RuntimeError("Memory file is unreadable; no data was overwritten.") from exc
        if not isinstance(raw, list) or len(raw) > self.MAX_ENTRIES:
            raise RuntimeError("Memory file has an invalid structure or exceeds limits.")
        seen_ids: set[str] = set()
        for item in raw:
            if not isinstance(item, dict) or not all(k in item for k in ("id", "created_at", "text")):
                raise RuntimeError("Memory file contains an invalid entry.")
            memory_id = item["id"]
            created_at = item["created_at"]
            note_text = item["text"]
            if (not isinstance(memory_id, str) or not memory_id.strip() or len(memory_id) > 128
                    or memory_id in seen_ids):
                raise RuntimeError("Memory file contains an invalid or duplicate entry ID.")
            if not isinstance(created_at, str) or not created_at or len(created_at) > 64:
                raise RuntimeError("Memory file contains an invalid creation timestamp.")
            if not isinstance(note_text, str) or not note_text.strip() or len(note_text) > self.MAX_TEXT:
                raise RuntimeError("Memory file contains invalid note text.")
            category = item.get("category")
            if category is not None and (
                not isinstance(category, str)
                or category not in {"note", "preference", "lesson"}
            ):
                raise RuntimeError("Memory file contains an invalid note category.")
            provenance = item.get("provenance")
            if provenance is not None and (
                not isinstance(provenance, str) or not provenance or len(provenance) > 64
            ):
                raise RuntimeError("Memory file contains invalid provenance metadata.")
            seen_ids.add(memory_id)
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
            item = {
                "id": uuid4().hex,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "category": category,
                "provenance": "owner_explicit",
                "text": text.strip(),
            }
            entries.append(item)
            self._save(entries)
            return dict(item)

    def list(self, limit: int = 50) -> list[dict]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        with self._lock, file_lock(self.path):
            return [dict(item) for item in self._load()[-limit:]]

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        """Return bounded lexical matches; callers must gate this with consent."""
        if not isinstance(query, str) or len(query) > 20_000:
            raise ValueError("query must be text up to 20000 characters.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
            raise ValueError("limit must be between 1 and 10.")
        tokens = set(re.findall(r"[a-z0-9_]{2,}", query.casefold()))
        if not tokens:
            return []
        with self._lock, file_lock(self.path):
            entries = [dict(item) for item in self._load()]
        ranked = []
        for position, item in enumerate(entries):
            text_tokens = set(re.findall(r"[a-z0-9_]{2,}", item["text"].casefold()))
            overlap = len(tokens & text_tokens)
            if tokens and overlap == 0:
                continue
            ranked.append((overlap, position, item))
        ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return [
            {key: item[key] for key in (
                "id", "category", "provenance", "created_at", "updated_at",
                "confidence", "correction_history", "text",
            ) if key in item}
            for _, _, item in ranked[:limit]
        ]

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
    """Persist explicit per-owner memory-context consent; missing means disabled."""

    MAX_FILE_BYTES = 1024 * 1024
    _OWNER_KEY = re.compile(r"^[0-9a-f]{64}$")

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().absolute()
        self._lock = RLock()

    @staticmethod
    def _owner_key(owner_id: str) -> str:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError("owner_id must be non-empty text up to 256 characters.")
        return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()

    def _load(self) -> dict[str, bool]:
        try:
            payload = read_bounded_regular_file(
                self.path, max_bytes=self.MAX_FILE_BYTES, missing_ok=True
            )
            if payload is None:
                return {}
        except LocalFileTooLargeError as exc:
            raise RuntimeError(
                "Memory consent state exceeds the maximum supported size."
            ) from exc
        except OSError as exc:
            raise RuntimeError(
                "Memory consent state is unreadable; no state was overwritten."
            ) from exc

        def reject_duplicate_keys(pairs):
            parsed = {}
            for key, value in pairs:
                if key in parsed:
                    raise ValueError("duplicate JSON object key")
                parsed[key] = value
            return parsed

        def reject_nonstandard_constant(value):
            raise ValueError("non-standard JSON constant")

        try:
            raw = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=reject_duplicate_keys,
                parse_constant=reject_nonstandard_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
            raise RuntimeError(
                "Memory consent state is unreadable; no state was overwritten."
            ) from exc
        if not isinstance(raw, dict) or any(
            not isinstance(key, str)
            or self._OWNER_KEY.fullmatch(key) is None
            or type(value) is not bool
            for key, value in raw.items()
        ):
            raise RuntimeError("Memory consent state has an invalid structure.")
        return raw

    def is_enabled(self, owner_id: str) -> bool:
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            return self._load().get(key, False)

    def set_enabled(self, owner_id: str, enabled: bool) -> None:
        """Persist a consent decision supplied by an explicit user action."""
        if type(enabled) is not bool:
            raise TypeError("enabled must be a boolean consent decision.")
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            state = self._load()
            state[key] = enabled
            atomic_write_json(self.path, state)


class MemoryContextAdapter:
    """Expose a store to conversations only when explicit consent is enabled."""

    def __init__(self, store: MemoryStore, *, enabled: bool):
        if not isinstance(store, MemoryStore):
            raise TypeError("store must be a MemoryStore.")
        if type(enabled) is not bool:
            raise TypeError("enabled must be a boolean consent decision.")
        self.store = store
        self.context_enabled = enabled

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        if not self.context_enabled:
            return []
        return self.store.context_entries(query=query, limit=limit)


class OwnerMemoryContextFactory:
    """Create isolated memory stores and consent-gated context adapters.

    ``store_for_owner`` is for explicit owner-directed note management and does
    not grant model-context access. ``__call__`` creates the conversation adapter
    and reads the authoritative consent callback on every construction. This
    factory never creates, infers, or persists consent itself.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        consent_for_owner: Callable[[str], bool],
    ):
        if not callable(consent_for_owner):
            raise TypeError("consent_for_owner must be callable.")
        self.root = Path(root).expanduser().resolve()
        self.consent_for_owner = consent_for_owner

    def store_for_owner(self, owner_id: str) -> MemoryStore:
        """Return the durable note store isolated to one validated local owner."""
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError("owner_id must be non-empty text up to 256 characters.")
        owner_key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        return MemoryStore(self.root / owner_key / "memory.json")

    def __call__(self, owner_id: str) -> MemoryContextAdapter:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError("owner_id must be non-empty text up to 256 characters.")
        enabled = self.consent_for_owner(owner_id)
        if type(enabled) is not bool:
            raise TypeError("owner memory consent must resolve to a boolean.")
        return MemoryContextAdapter(self.store_for_owner(owner_id), enabled=enabled)
