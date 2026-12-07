"""Small local memory store with bounded entries and explicit deletion.

Memory is opt-in at the call site. No network, embeddings, or model training occur.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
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

    def export_all(self) -> list[dict]:
        """Return a bounded snapshot for an explicit user-initiated export."""
        with self._lock, file_lock(self.path):
            return [dict(item) for item in self._load()]

    def duplicate_candidates(self, *, threshold: float = 0.85, limit: int = 100) -> list[dict]:
        """Return deterministic duplicate suggestions; never merge or delete entries."""
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0.5 <= threshold <= 1.0:
            raise ValueError("threshold must be between 0.5 and 1.0.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 2 <= limit <= 200:
            raise ValueError("limit must be between 2 and 200.")
        with self._lock, file_lock(self.path):
            entries = self._load()[-limit:]
        token_sets = []
        for entry in entries:
            tokens = {token.casefold() for token in re.findall(r"[^\\W_]{2,}", entry.get("text", ""), flags=re.UNICODE)}
            token_sets.append(tokens)
        candidates = []
        for left in range(len(entries)):
            if not token_sets[left]:
                continue
            for right in range(left + 1, len(entries)):
                if entries[left].get("category", "note") != entries[right].get("category", "note") or not token_sets[right]:
                    continue
                union = token_sets[left] | token_sets[right]
                score = len(token_sets[left] & token_sets[right]) / len(union)
                if score >= threshold:
                    candidates.append({
                        "left_id": entries[left]["id"], "right_id": entries[right]["id"],
                        "category": entries[left].get("category", "note"),
                        "similarity": round(score, 4),
                    })
        candidates.sort(key=lambda item: (-item["similarity"], item["left_id"], item["right_id"]))
        return candidates[:100]
    def update(self, memory_id: str, text: str, *, category: str = "note") -> dict | None:
        """Correct one existing entry without changing its stable ID or creation time."""
        if not isinstance(memory_id, str) or not memory_id.strip() or len(memory_id) > 128:
            raise ValueError("memory_id must be non-empty bounded text.")
        if not isinstance(text, str) or not text.strip() or len(text) > self.MAX_TEXT:
            raise ValueError(f"Memory text must be 1-{self.MAX_TEXT} characters.")
        if category not in {"note", "preference", "lesson"}:
            raise ValueError("category must be note, preference, or lesson.")
        with self._lock, file_lock(self.path):
            entries = self._load()
            for item in entries:
                if item["id"] == memory_id:
                    item["text"] = text.strip()
                    item["category"] = category
                    item["updated_at"] = datetime.now(timezone.utc).isoformat()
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
