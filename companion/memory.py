"""Small local memory store with bounded entries and explicit deletion.

Memory is opt-in at the call site. No network, embeddings, or model training occur.
"""
from __future__ import annotations

import json
import re
import math
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from uuid import uuid4

from core.json_file_store import atomic_write_json, file_lock
from core.structured_evidence import normalize_source_claims


def _remove_entries_preserving_lineage(entries: list[dict], removed_ids: set[str]) -> list[dict]:
    """Remove selected records and splice surviving supersession chains across them."""
    if not removed_ids:
        return entries
    by_id = {entry["id"]: entry for entry in entries}
    surviving = [entry for entry in entries if entry["id"] not in removed_ids]
    surviving_ids = {entry["id"] for entry in surviving}
    successors = {
        entry["id"]: entry.get("superseded_by")
        for entry in entries
        if entry.get("superseded_by") in by_id
    }
    links: list[tuple[str, str]] = []
    for entry in surviving:
        source = entry["id"]
        target = successors.get(source)
        visited = {source}
        while target in removed_ids and target not in visited:
            visited.add(target)
            target = successors.get(target)
        if target in surviving_ids and target not in visited:
            links.append((source, target))
    for entry in surviving:
        if entry.get("supersedes") in removed_ids:
            entry.pop("supersedes", None)
        if entry.get("superseded_by") in removed_ids:
            entry.pop("superseded_by", None)
    for source, target in links:
        by_id[source]["superseded_by"] = target
        by_id[target]["supersedes"] = source
    if links:
        linked_at = datetime.now(timezone.utc).isoformat()
        for source, target in links:
            by_id[source]["supersession_updated_at"] = linked_at
            by_id[target]["supersession_updated_at"] = linked_at
    return surviving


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
            try:
                created_at_value = item.get("created_at")
                created_at = (
                    datetime.fromisoformat(created_at_value.replace("Z", "+00:00"))
                    if isinstance(created_at_value, str) and len(created_at_value) <= 64
                    else None
                )
                updated_at_value = item.get("updated_at")
                updated_at = (
                    datetime.fromisoformat(updated_at_value.replace("Z", "+00:00"))
                    if isinstance(updated_at_value, str) and len(updated_at_value) <= 64
                    else None
                ) if updated_at_value is not None else None
                if (
                    created_at is None or created_at.tzinfo is None or created_at.utcoffset() is None
                    or (updated_at_value is not None and (
                        updated_at is None or updated_at.tzinfo is None or updated_at.utcoffset() is None
                    ))
                ):
                    raise ValueError("Memory lifecycle timestamps must include a timezone.")
                created_at = created_at.astimezone(timezone.utc)
                updated_at = updated_at.astimezone(timezone.utc) if updated_at is not None else None
                if updated_at is not None and updated_at < created_at:
                    raise ValueError("Memory update predates creation.")
                self._validate_importance(item.get("importance", 0.5))
                self._validate_confidence(item.get("confidence"))
                self._validate_provenance(item.get("provenance", "legacy_unknown"))
                self._parse_expiry(item.get("expires_at"))
            except (OverflowError, TypeError, ValueError) as exc:
                raise RuntimeError("Memory file contains invalid lifecycle metadata.") from exc
            for relation in ("supersedes", "superseded_by"):
                related_id = item.get(relation)
                if related_id is not None and (
                    not isinstance(related_id, str) or not related_id
                    or related_id != related_id.strip() or len(related_id) > 128
                    or any(ord(char) < 32 or ord(char) == 127 for char in related_id)
                    or related_id == item["id"]
                ):
                    raise RuntimeError("Memory file contains invalid supersession metadata.")
            if type(item.get("retention_pinned", False)) is not bool:
                raise RuntimeError("Memory file contains invalid retention pin metadata.")
            history = item.get("correction_history", [])
            if not isinstance(history, list) or len(history) > 20:
                raise RuntimeError("Memory file contains invalid correction history.")
            previous_revision_time = None
            for revision in history:
                if not isinstance(revision, dict):
                    raise RuntimeError("Memory file contains malformed correction history.")
                revision_text = revision.get("text")
                revision_category = revision.get("category")
                recorded_at = revision.get("recorded_at")
                revision_provenance = revision.get("provenance", "legacy_unknown")
                try:
                    revision_confidence = self._validate_confidence(revision.get("confidence"))
                    self._validate_provenance(revision_provenance)
                    parsed_recorded_at = (
                        datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
                        if isinstance(recorded_at, str) and len(recorded_at) <= 64
                        else None
                    )
                except (TypeError, ValueError) as exc:
                    raise RuntimeError("Memory file contains malformed correction history.") from exc
                if (
                    not isinstance(revision_text, str)
                    or not revision_text.strip() or len(revision_text) > self.MAX_TEXT
                    or revision_text != revision_text.strip()
                    or not isinstance(revision_category, str)
                    or revision_category not in {"note", "preference", "lesson"}
                    or parsed_recorded_at is None
                    or parsed_recorded_at.tzinfo is None
                    or parsed_recorded_at.utcoffset() is None
                ):
                    raise RuntimeError("Memory file contains malformed correction history.")
                revision_time = parsed_recorded_at.astimezone(timezone.utc)
                if (
                    (previous_revision_time is not None and revision_time < previous_revision_time)
                    or revision_time < created_at
                    or (updated_at is not None and revision_time > updated_at)
                ):
                    raise RuntimeError("Memory file contains correction history outside its lifecycle.")
                previous_revision_time = revision_time
        ids = [item["id"] for item in raw]
        if any(
            not isinstance(value, str) or not value
            or value != value.strip() or len(value) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            for value in ids
        ):
            raise RuntimeError("Memory file contains a noncanonical memory identifier.")
        if len(set(ids)) != len(ids):
            raise RuntimeError("Memory file contains duplicate memory identifiers.")
        by_id = {item["id"]: item for item in raw}
        edges: dict[str, str] = {}
        for item in raw:
            old_id = item.get("supersedes")
            new_id = item.get("superseded_by")
            if old_id is not None and old_id in by_id:
                if by_id[old_id].get("superseded_by") != item["id"]:
                    raise RuntimeError("Memory file contains non-reciprocal supersession metadata.")
                edges[old_id] = item["id"]
            if new_id is not None and new_id in by_id:
                if by_id[new_id].get("supersedes") != item["id"]:
                    raise RuntimeError("Memory file contains non-reciprocal supersession metadata.")
                edges[item["id"]] = new_id
        visited: set[str] = set()
        for memory_id in ids:
            current = memory_id
            path: set[str] = set()
            while current in edges and current not in visited:
                if current in path:
                    raise RuntimeError("Memory file contains a circular supersession chain.")
                path.add(current)
                current = edges[current]
            if current in path:
                raise RuntimeError("Memory file contains a circular supersession chain.")
            visited.update(path)
        return raw

    def _save(self, entries: list[dict]) -> None:
        atomic_write_json(self.path, entries[-self.MAX_ENTRIES:])

    @staticmethod
    def _validate_memory_id(memory_id: str) -> str:
        """Require one exact canonical opaque memory identifier."""
        if (
            not isinstance(memory_id, str) or not memory_id
            or memory_id != memory_id.strip() or len(memory_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in memory_id)
        ):
            raise ValueError("memory_id must be canonical non-empty bounded text.")
        return memory_id

    @staticmethod
    def _parse_expiry(value: str | None) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, str) or len(value) > 64:
            raise ValueError("expires_at must be an ISO-8601 timestamp with timezone.")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("expires_at must be an ISO-8601 timestamp with timezone.") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("expires_at must include a timezone.")
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _validate_importance(value: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError("importance must be a finite number between 0 and 1.")
        return float(value)

    @staticmethod
    def _validate_confidence(value: float | None) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError("confidence must be a finite number between 0 and 1.")
        return float(value)

    @staticmethod
    def _validate_provenance(value: str) -> str:
        allowed = {"owner_explicit", "owner_confirmed", "imported", "legacy_unknown"}
        if not isinstance(value, str) or value not in allowed:
            raise ValueError("provenance must be owner_explicit, owner_confirmed, imported, or legacy_unknown.")
        return value

    def add(
        self, text: str, *, category: str = "note",
        importance: float = 0.5, expires_at: str | None = None,
        provenance: str = "owner_explicit", confidence: float | None = None,
        claim_key: str | None = None, claim_value: str | None = None,
    ) -> dict:
        if not isinstance(text, str) or not text.strip() or len(text) > self.MAX_TEXT:
            raise ValueError(f"Memory text must be 1-{self.MAX_TEXT} characters.")
        if category not in {"note", "preference", "lesson"}:
            raise ValueError("category must be note, preference, or lesson.")
        importance = self._validate_importance(importance)
        expiry = self._parse_expiry(expires_at)
        provenance = self._validate_provenance(provenance)
        confidence = self._validate_confidence(confidence)
        if claim_key is not None or claim_value is not None:
            claim = normalize_source_claims("owner_memory", [{
                "claim_key": claim_key, "claim_value": claim_value, "text": text.strip(),
            }])[0]
        else:
            claim = None
        with self._lock, file_lock(self.path):
            entries = self._load()
            item = {"id": uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
                    "category": category, "text": text.strip(), "importance": importance,
                    "expires_at": expiry.isoformat() if expiry else None,
                    "retention_pinned": False,
                    "provenance": provenance, "confidence": confidence}
            if claim is not None:
                item["claim_key"] = claim["claim_key"]
                item["claim_value"] = claim["claim_value"]
            entries.append(item)
            self._save(entries)
            return dict(item)

    def retention_status(self, *, now: datetime | None = None) -> list[dict]:
        """Inspect expiry state without deleting, rewriting, or hiding saved entries."""
        current = now or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("now must be a timezone-aware datetime.")
        current = current.astimezone(timezone.utc)
        with self._lock, file_lock(self.path):
            entries = self._load()
        statuses = []
        for item in entries:
            expiry = self._parse_expiry(item.get("expires_at"))
            statuses.append({
                "id": item["id"],
                "importance": self._validate_importance(item.get("importance", 0.5)),
                "confidence": self._validate_confidence(item.get("confidence")),
                "provenance": self._validate_provenance(item.get("provenance", "legacy_unknown")),
                "expires_at": expiry.isoformat() if expiry else None,
                "retention_pinned": item.get("retention_pinned", False),
                "status": ("pinned" if item.get("retention_pinned", False)
                           else "expired" if expiry and expiry <= current else "active"),
            })
        return statuses

    def set_retention_pinned(self, memory_id: str, pinned: bool) -> dict | None:
        """Set an owner-controlled retention pin without changing memory content."""
        self._validate_memory_id(memory_id)
        if type(pinned) is not bool:
            raise ValueError("pinned must be a boolean.")
        with self._lock, file_lock(self.path):
            entries = self._load()
            for item in entries:
                if item["id"] == memory_id:
                    item["retention_pinned"] = pinned
                    item["retention_updated_at"] = datetime.now(timezone.utc).isoformat()
                    self._save(entries)
                    return dict(item)
        return None

    def delete_expired(self, memory_ids: list[str], *, now: datetime | None = None) -> dict:
        """Delete only explicitly selected entries that are still expired at commit time."""
        if not isinstance(memory_ids, list) or not 1 <= len(memory_ids) <= 200:
            raise ValueError("Select between 1 and 200 unique canonical memory IDs.")
        for memory_id in memory_ids:
            self._validate_memory_id(memory_id)
        if len(set(memory_ids)) != len(memory_ids):
            raise ValueError("Select between 1 and 200 unique canonical memory IDs.")
        current = now or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("now must be a timezone-aware datetime.")
        current = current.astimezone(timezone.utc)
        selected = set(memory_ids)
        with self._lock, file_lock(self.path):
            entries = self._load()
            deleted, skipped = [], []
            for item in entries:
                if item["id"] not in selected:
                    continue
                expiry = self._parse_expiry(item.get("expires_at"))
                if expiry is not None and expiry <= current and not item.get("retention_pinned", False):
                    deleted.append(item["id"])
                else:
                    skipped.append(item["id"])
            if deleted:
                retained = _remove_entries_preserving_lineage(entries, set(deleted))
                self._save(retained)
        return {"deleted_ids": deleted, "skipped_ids": skipped}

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
            tokens = {token.casefold() for token in re.findall(r"[^\W_]{2,}", entry.get("text", ""), flags=re.UNICODE)}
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
    def contradiction_candidates(self, *, min_overlap: float = 0.5, limit: int = 100) -> list[dict]:
        """Return conservative, read-only conflict signals; never decide which entry is true."""
        if isinstance(min_overlap, bool) or not isinstance(min_overlap, (int, float)) or not 0.25 <= min_overlap <= 1.0:
            raise ValueError("min_overlap must be between 0.25 and 1.0.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 2 <= limit <= 200:
            raise ValueError("limit must be between 2 and 200.")
        with self._lock, file_lock(self.path):
            entries = self._load()[-limit:]

        opposites = (("like", "dislike"), ("love", "hate"), ("prefer", "avoid"),
                     ("allow", "forbid"), ("enable", "disable"), ("want", "reject"),
                     ("supports", "opposes"), ("increase", "decrease"))
        conflict_words = {word for pair in opposites for word in pair}
        negations = {"no", "not", "never", "don't", "doesn't", "didn't", "cannot", "can't"}
        candidates = []
        for left_index, left in enumerate(entries):
            left_tokens = {token.casefold() for token in re.findall(r"[^\W_]{2,}", left.get("text", ""), flags=re.UNICODE)}
            for right in entries[left_index + 1:]:
                if left.get("category", "note") != right.get("category", "note"):
                    continue
                right_tokens = {token.casefold() for token in re.findall(r"[^\W_]{2,}", right.get("text", ""), flags=re.UNICODE)}
                if not left_tokens or not right_tokens:
                    continue
                left_base = left_tokens - conflict_words - negations
                right_base = right_tokens - conflict_words - negations
                union = left_base | right_base
                overlap = len(left_base & right_base) / len(union) if union else 0.0
                signals = []
                if bool(left_tokens & negations) != bool(right_tokens & negations):
                    signals.append("negation_polarity")
                for positive, negative in opposites:
                    if (positive in left_tokens and negative in right_tokens) or (negative in left_tokens and positive in right_tokens):
                        signals.append("opposing_terms")
                        break
                left_numbers = set(re.findall(r"(?<!\w)\d+(?:\.\d+)?(?!\w)", left.get("text", "")))
                right_numbers = set(re.findall(r"(?<!\w)\d+(?:\.\d+)?(?!\w)", right.get("text", "")))
                if left_numbers and right_numbers and left_numbers != right_numbers:
                    signals.append("different_numeric_values")
                if signals and overlap >= min_overlap:
                    candidates.append({
                        "left_id": left["id"], "right_id": right["id"],
                        "category": left.get("category", "note"),
                        "shared_context_overlap": round(overlap, 4),
                        "signals": sorted(set(signals)),
                    })
        candidates.sort(key=lambda item: (-item["shared_context_overlap"], item["left_id"], item["right_id"]))
        return candidates[:100]

    def get(self, memory_id: str) -> dict | None:
        """Read one bounded entry by opaque ID for an authenticated owner review."""
        self._validate_memory_id(memory_id)
        with self._lock, file_lock(self.path):
            for item in self._load():
                if item["id"] == memory_id:
                    return dict(item)
        return None

    def update(self, memory_id: str, text: str, *, category: str = "note") -> dict | None:
        """Correct one existing entry without changing its stable ID or creation time."""
        self._validate_memory_id(memory_id)
        if not isinstance(text, str) or not text.strip() or len(text) > self.MAX_TEXT:
            raise ValueError(f"Memory text must be 1-{self.MAX_TEXT} characters.")
        if category not in {"note", "preference", "lesson"}:
            raise ValueError("category must be note, preference, or lesson.")
        with self._lock, file_lock(self.path):
            entries = self._load()
            for item in entries:
                if item["id"] == memory_id:
                    recorded_at = datetime.now(timezone.utc).isoformat()
                    history = item.setdefault("correction_history", [])
                    history.append({
                        "text": item["text"],
                        "category": item.get("category", "note"),
                        "provenance": item.get("provenance", "legacy_unknown"),
                        "confidence": item.get("confidence"),
                        "recorded_at": recorded_at,
                    })
                    del history[:-20]
                    item["text"] = text.strip()
                    item.pop("claim_key", None)
                    item.pop("claim_value", None)
                    item["category"] = category
                    item["updated_at"] = recorded_at
                    item["provenance"] = "owner_confirmed"
                    item["confidence"] = 1.0
                    self._save(entries)
                    return dict(item)
            return None


    def supersede(self, old_memory_id: str, new_memory_id: str) -> dict | None:
        """Explicitly link a newer memory to the fact it supersedes; retain both records."""
        for value in (old_memory_id, new_memory_id):
            if (
                not isinstance(value, str) or not value
                or value != value.strip() or len(value) > 128
                or any(ord(char) < 32 or ord(char) == 127 for char in value)
            ):
                raise ValueError("memory IDs must be canonical non-empty bounded text.")
        if old_memory_id == new_memory_id:
            raise ValueError("A memory cannot supersede itself.")
        with self._lock, file_lock(self.path):
            entries = self._load()
            by_id = {item["id"]: item for item in entries}
            old, new = by_id.get(old_memory_id), by_id.get(new_memory_id)
            if old is None or new is None:
                return None
            existing = old.get("superseded_by")
            if existing not in (None, new_memory_id):
                raise ValueError("Memory already has a different superseding record.")
            prior = new.get("supersedes")
            if prior not in (None, old_memory_id):
                raise ValueError("New memory already supersedes a different record.")
            current = new_memory_id
            seen: set[str] = set()
            while current in by_id and current not in seen:
                if current == old_memory_id:
                    raise ValueError("Supersession would create a circular memory chain.")
                seen.add(current)
                current = by_id[current].get("superseded_by")
                if current is None:
                    break
            if current in seen:
                raise RuntimeError("Existing memory supersession chain is circular.")
            old["superseded_by"] = new_memory_id
            new["supersedes"] = old_memory_id
            linked_at = datetime.now(timezone.utc).isoformat()
            old["supersession_updated_at"] = linked_at
            new["supersession_updated_at"] = linked_at
            self._save(entries)
            return {"superseded_id": old_memory_id, "superseding_id": new_memory_id,
                    "linked_at": linked_at}

    def confirm(self, memory_id: str) -> dict | None:
        """Record an explicit owner confirmation without changing memory text."""
        self._validate_memory_id(memory_id)
        with self._lock, file_lock(self.path):
            entries = self._load()
            for item in entries:
                if item["id"] == memory_id:
                    item["updated_at"] = datetime.now(timezone.utc).isoformat()
                    item["provenance"] = "owner_confirmed"
                    item["confidence"] = 1.0
                    self._save(entries)
                    return dict(item)
            return None

    def delete(self, memory_id: str) -> bool:
        """Delete one exact opaque ID; reject malformed or unbounded identifiers."""
        self._validate_memory_id(memory_id)
        with self._lock, file_lock(self.path):
            entries = self._load()
            if not any(item["id"] == memory_id for item in entries):
                return False
            remaining = _remove_entries_preserving_lineage(entries, {memory_id})
            self._save(remaining)
            return True

    def clear(self) -> int:
        """Explicit destructive operation; callers must obtain user approval first."""
        with self._lock, file_lock(self.path):
            entries = self._load()
            self._save([])
            return len(entries)
