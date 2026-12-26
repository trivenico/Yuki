"""Small local memory store with bounded entries and explicit deletion.

Memory is opt-in at the call site. Retrieval can use an explicitly injected,
local/approved embedding callback; this module never creates network clients or
trains model weights.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Callable, Sequence
from uuid import uuid4

from core.compute import PythonSimilarityBackend
from core.json_file_store import atomic_write_json, file_lock


_SIMILARITY_BACKEND = PythonSimilarityBackend()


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
                or owner_id != owner_id.strip() or len(owner_id) > 256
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
        embed: Callable[[str], Sequence[float]] | None = None,
        lexical_weight: float = 0.35,
    ):
        if not isinstance(store, MemoryStore):
            raise TypeError("store must be a MemoryStore.")
        if type(enabled) is not bool and not callable(enabled):
            raise TypeError("enabled must be a bool or zero-argument callback.")
        if embed is not None and not callable(embed):
            raise TypeError("embed must be callable or None.")
        if (isinstance(lexical_weight, bool)
                or not isinstance(lexical_weight, (int, float))
                or not math.isfinite(lexical_weight)
                or not 0 <= lexical_weight <= 1):
            raise ValueError("lexical_weight must be finite and between 0 and 1.")
        self.store = store
        self._enabled = enabled
        self.lifecycle_path = Path(lifecycle_path) if lifecycle_path is not None else None
        self.embed = embed
        self.lexical_weight = float(lexical_weight)

    @staticmethod
    def _embedding(value: Sequence[float]) -> tuple[float, ...]:
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise ValueError("memory embedding provider must return a numeric sequence.")
        if not 1 <= len(value) <= 8192:
            raise ValueError("memory embedding dimension is outside the supported range.")
        vector = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError("memory embedding values must be finite numbers.")
            try:
                number = float(item)
            except (OverflowError, TypeError, ValueError) as exc:
                raise ValueError("memory embedding values must be finite numbers.") from exc
            if not math.isfinite(number):
                raise ValueError("memory embedding values must be finite numbers.")
            vector.append(number)
        if not any(vector):
            raise ValueError("zero memory embeddings cannot be compared.")
        return tuple(vector)

    @staticmethod
    def _cosine(left: tuple[float, ...], right: tuple[float, ...]) -> float:
        if len(left) != len(right):
            raise ValueError("memory embedding dimensions do not match.")
        # Share the bounded, numerically stable CPU reference with the rest
        # of the compute layer. Inputs are already validated and owner-scoped.
        return _SIMILARITY_BACKEND.top_k_cosine(
            left, [right], k=1
        )[0].score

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
        query_terms = [
            token.casefold()
            for token in re.findall(r"[^\W_]{2,}", query, flags=re.UNICODE)
        ]
        query_frequency = Counter(query_terms)
        # Without an embedding provider, an empty lexical query cannot be
        # ranked meaningfully. Semantic mode can still answer punctuation,
        # short-token and non-lexical queries from their embedding.
        if not query_terms and self.embed is None:
            return []
        entries = self.store.list(limit=200)
        if not entries:
            return []

        # Build a bounded owner-local BM25 index in memory. No text or
        # embeddings are persisted by this retrieval adapter.
        documents = []
        document_frequency: Counter[str] = Counter()
        for index, entry in enumerate(entries):
            content = entry.get("text", "")
            terms = [
                token.casefold()
                for token in re.findall(r"[^\W_]{2,}", content, flags=re.UNICODE)
            ]
            documents.append((index, entry, terms))
            document_frequency.update(set(terms))
        average_length = (
            sum(len(terms) for _, _, terms in documents) / len(documents)
            if documents else 0.0
        )
        k1, b = 1.2, 0.75
        lexical_scores: dict[int, float] = {}
        for index, _entry, terms in documents:
            frequencies = Counter(terms)
            score = 0.0
            for term, query_count in query_frequency.items():
                frequency = frequencies.get(term, 0)
                if not frequency:
                    continue
                doc_frequency = document_frequency[term]
                inverse_frequency = math.log(
                    1.0 + (len(documents) - doc_frequency + 0.5)
                    / (doc_frequency + 0.5)
                )
                denominator = frequency + k1 * (
                    1.0 - b + b * len(terms) / max(average_length, 1.0)
                )
                score += (
                    inverse_frequency
                    * (frequency * (k1 + 1.0) / denominator)
                    * (1.0 + math.log(query_count))
                )
            lexical_scores[index] = score

        ranked = []
        if self.embed is None:
            ranked = [
                (score, index, entry)
                for index, entry, _terms in documents
                if (score := lexical_scores[index]) > 0.0
            ]
            ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        else:
            # The caller injects a local or explicitly approved embedding
            # provider. Embeddings are computed only after consent and owner
            # isolation have been checked, and are never persisted here.
            query_vector = self._embedding(self.embed(query))
            for index, entry, _terms in documents:
                content = entry.get("text", "")
                content_vector = self._embedding(self.embed(content))
                semantic = self._cosine(query_vector, content_vector)
                lexical = lexical_scores[index] / (lexical_scores[index] + 1.0)
                score = (
                    self.lexical_weight * lexical
                    + (1.0 - self.lexical_weight) * ((semantic + 1.0) / 2.0)
                )
                ranked.append((score, index, entry))
            ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        selected = [entry for _, _, entry in ranked[:limit]]
        # Re-check revocation after disk I/O so a concurrent disable does not
        # return context that was selected using a stale consent snapshot.
        return selected if self.enabled else []
