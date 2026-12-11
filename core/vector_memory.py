"""Local long-term lexical memory; no embeddings or network calls."""
import re
from pathlib import Path
from companion.memory import MemoryStore


class VectorMemory:
    def __init__(self, path: str | Path = "yuki_memory.json"):
        self.store = MemoryStore(path)

    @staticmethod
    def _tokens(text):
        return set(re.findall(r"[a-z0-9_]{2,}", text.lower()))

    def remember(self, text, *, category="lesson", provenance="owner_explicit",
                 claim_key=None, claim_value=None):
        return self.store.add(
            text, category=category, provenance=provenance,
            claim_key=claim_key, claim_value=claim_value,
        )

    def search(self, query, *, limit=5, allowed_source_ids=None):
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise ValueError("Search query must be non-empty and bounded.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("limit must be between 1 and 20.")
        if allowed_source_ids is not None and (
            not isinstance(allowed_source_ids, set)
            or len(allowed_source_ids) > 120_000
            or any(not isinstance(value, str) or not value or len(value) > 128
                   for value in allowed_source_ids)
        ):
            raise ValueError("allowed_source_ids must be a bounded set of record IDs.")
        tokens = self._tokens(query)
        if not tokens:
            return []

        # Search the complete bounded memory snapshot, not only the newest 200
        # entries. Knowledge chunks can be older than ordinary notes; limiting
        # the candidate window before applying the trusted-source allowlist
        # silently made those active documents undiscoverable.
        entries = self.store.export_all()
        ranked = []
        for item in entries:
            if allowed_source_ids is not None and item.get("id") not in allowed_source_ids:
                continue
            content_tokens = self._tokens(item["text"])
            overlap = len(tokens & content_tokens)
            if overlap:
                ranked.append((overlap / max(1, len(tokens | content_tokens)), item))
        ranked.sort(key=lambda row: (row[0], row[1]["created_at"]), reverse=True)
        return [{"score": round(score, 4), **item} for score, item in ranked[:limit]]
