"""Small local memory store with bounded entries and explicit deletion.

Memory is opt-in at the call site. No network, embeddings, or model training occur.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Callable
from uuid import uuid4

from core.json_file_store import atomic_write_json, file_lock
from core.semantic_memory import rank_semantic_memories

_CJK_RUN = re.compile("[" + chr(0x3040) + "-" + chr(0x30ff) + chr(0x3400) + "-" + chr(0x9fff) + chr(0xac00) + "-" + chr(0xd7af) + "]+")


def _memory_search_tokens(value: str) -> Counter[str]:
    """Count Unicode terms, including overlapping CJK bigrams.

    Keeping term frequency (rather than reducing each document to a set) lets
    the BM25-style ranker distinguish one mention from repeated, relevant use.
    """
    normalized = unicodedata.normalize("NFKC", value).casefold()
    tokens = Counter(re.findall(r"\w{2,}", normalized, flags=re.UNICODE))
    for run in _CJK_RUN.findall(normalized):
        if len(run) == 1:
            tokens[run] += 1
        else:
            tokens.update(run[index:index + 2] for index in range(len(run) - 1))
    return tokens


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
        query_tokens = _memory_search_tokens(query)
        if not query_tokens:
            return []
        with self._lock, file_lock(self.path):
            entries = [dict(item) for item in self._load()]
        if not entries:
            return []
        tokenized = [_memory_search_tokens(item["text"]) for item in entries]
        document_frequency = Counter(
            token for document in tokenized for token in document
        )
        average_length = max(
            1.0, sum(sum(document.values()) for document in tokenized) / len(tokenized)
        )
        query_phrase = " ".join(unicodedata.normalize("NFKC", query).casefold().split())
        ranked = []
        for position, (item, document) in enumerate(zip(entries, tokenized)):
            matched = query_tokens & document
            if not matched:
                continue
            length_norm = 0.25 + 0.75 * sum(document.values()) / average_length
            score = 0.0
            for token in matched:
                frequency = document[token]
                inverse_frequency = math.log(
                    1.0 + (len(entries) - document_frequency[token] + 0.5)
                    / (document_frequency[token] + 0.5)
                )
                score += inverse_frequency * (frequency * 2.2) / (frequency + 1.2 * length_norm)
            coverage = len(matched) / len(query_tokens)
            score *= 0.5 + 0.5 * coverage
            normalized_text = " ".join(unicodedata.normalize("NFKC", item["text"]).casefold().split())
            if query_phrase and query_phrase in normalized_text:
                score += 2.0
            if item.get("category") == "preference":
                score += 0.05
            ranked.append((score, position, item))
        ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return [
            {key: item[key] for key in (
                "id", "category", "provenance", "created_at", "updated_at",
                "confidence", "correction_history", "text",
            ) if key in item}
            for _, _, item in ranked[:limit]
        ]

    def update(
        self, memory_id: str, text: str, *,
        category: str | None = None, confidence: float | None = None,
    ) -> dict | None:
        """Correct an existing memory while retaining bounded correction history."""
        if not isinstance(memory_id, str) or not memory_id.strip():
            raise ValueError("memory_id must be non-empty text.")
        if not isinstance(text, str) or not text.strip() or len(text) > self.MAX_TEXT:
            raise ValueError(f"Memory text must be 1-{self.MAX_TEXT} characters.")
        if category is not None and (
            not isinstance(category, str) or category not in {"note", "preference", "lesson"}
        ):
            raise ValueError("category must be note, preference, or lesson.")
        if confidence is not None and (
            isinstance(confidence, bool) or not isinstance(confidence, (int, float))
            or not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0
        ):
            raise ValueError("confidence must be a finite number between 0 and 1.")
        with self._lock, file_lock(self.path):
            entries = self._load()
            for item in entries:
                if item["id"] != memory_id:
                    continue
                history = item.get("correction_history", [])
                if not isinstance(history, list):
                    raise RuntimeError("Memory correction history is invalid.")
                history = list(history[-19:])
                history.append({
                    "corrected_at": datetime.now(timezone.utc).isoformat(),
                    "previous_text": item["text"],
                })
                item["correction_history"] = history
                item["text"] = text.strip()
                item["updated_at"] = datetime.now(timezone.utc).isoformat()
                item["provenance"] = "owner_corrected"
                if category is not None:
                    item["category"] = category
                if confidence is not None:
                    item["confidence"] = float(confidence)
                self._save(entries)
                return dict(item)
            return None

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

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self._lock = RLock()

    @staticmethod
    def _owner_key(owner_id: str) -> str:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError("owner_id must be non-empty text up to 256 characters.")
        return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()

    def _load(self) -> dict[str, bool]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Memory consent state is unreadable; no state was overwritten.") from exc
        if not isinstance(raw, dict) or any(
            not isinstance(key, str) or not isinstance(value, bool)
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

    def delete_owner(self, owner_id: str) -> bool:
        """Remove the owner's consent record; missing state remains disabled."""
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            state = self._load()
            if key not in state:
                return False
            del state[key]
            atomic_write_json(self.path, state)
            return True


class MemoryContextAdapter:
    """Expose a store to conversations only when explicit consent is enabled."""

    def __init__(self, store: MemoryStore, *, enabled: bool, semantic_embedder=None):
        if not isinstance(store, MemoryStore):
            raise TypeError("store must be a MemoryStore.")
        if type(enabled) is not bool:
            raise TypeError("enabled must be a boolean consent decision.")
        self.store = store
        self.context_enabled = enabled
        self.semantic_embedder = semantic_embedder

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        if not self.context_enabled:
            return []
        lexical = self.store.context_entries(query=query, limit=limit)
        if not lexical or self.semantic_embedder is None:
            return lexical
        lexical_scores = {
            item["id"]: float(len(lexical) - position)
            for position, item in enumerate(lexical)
            if isinstance(item.get("id"), str)
        }
        try:
            return rank_semantic_memories(
                query, lexical, embedder=self.semantic_embedder,
                lexical_scores=lexical_scores, limit=limit,
            )
        except Exception:
            return lexical


class OwnerMemoryContextFactory:
    """Create isolated memory context adapters for authenticated owners.

    The consent callback must read an explicit, authoritative owner preference.
    This factory deliberately does not create, infer, or persist consent itself.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        consent_for_owner: Callable[[str], bool],
        semantic_embedder_for_owner: Callable[[str], object | None] | None = None,
    ):
        if not callable(consent_for_owner):
            raise TypeError("consent_for_owner must be callable.")
        self.root = Path(root).expanduser().resolve()
        self.consent_for_owner = consent_for_owner
        if semantic_embedder_for_owner is not None and not callable(semantic_embedder_for_owner):
            raise TypeError("semantic_embedder_for_owner must be callable.")
        self.semantic_embedder_for_owner = semantic_embedder_for_owner

    def __call__(self, owner_id: str) -> MemoryContextAdapter:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError("owner_id must be non-empty text up to 256 characters.")
        enabled = self.consent_for_owner(owner_id)
        if type(enabled) is not bool:
            raise TypeError("owner memory consent must resolve to a boolean.")
        owner_key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        store = MemoryStore(self.root / owner_key / "memory.json")
        embedder = (
            self.semantic_embedder_for_owner(owner_id)
            if enabled and self.semantic_embedder_for_owner is not None else None
        )
        return MemoryContextAdapter(store, enabled=enabled, semantic_embedder=embedder)
