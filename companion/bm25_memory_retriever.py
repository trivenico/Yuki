"""Optional local BM25 retriever for consented owner memory.

Uses the open-source BM25S sparse-ranking implementation in-process. It receives
only active snapshot records and returns IDs; CompanionMemory materializes all
returned content from its canonical store snapshot.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any


_TOKEN = re.compile(r"[^\W_]{2,}", re.UNICODE)


def _tokens(value: str) -> list[str]:
    return _TOKEN.findall(unicodedata.normalize("NFC", value).casefold())


class BM25MemoryRetriever:
    """Rank an already-authorized memory snapshot without network access."""

    def __init__(self, *, k1: float = 1.5, b: float = 0.75):
        for name, value, minimum, maximum in (
            ("k1", k1, 0.0, 3.0),
            ("b", b, 0.0, 1.0),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be a finite number in range")
            if not math.isfinite(value) or not minimum <= value <= maximum:
                raise ValueError(f"{name} must be a finite number in range")
        self.k1 = float(k1)
        self.b = float(b)

    def search(self, query: str, *, entries: Sequence[Mapping[str, Any]], limit: int) -> list[dict[str, str]]:
        """Return ranked IDs and normalized scores, never provider-authored memory text."""
        if not isinstance(query, str) or not query.strip() or len(query) > 4_000:
            raise ValueError("query must be non-empty bounded text")
        if not isinstance(entries, (list, tuple)) or len(entries) > 200:
            raise ValueError("entries must be a bounded snapshot")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")

        corpus = []
        identifiers = []
        aggregate_chars = 0
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise ValueError("memory snapshot entries must be mappings")
            memory_id, text = entry.get("id"), entry.get("text")
            if (
                not isinstance(memory_id, str) or not memory_id
                or memory_id != memory_id.strip() or len(memory_id) > 128
                or any(ord(char) < 32 or ord(char) == 127 for char in memory_id)
                or not isinstance(text, str) or not text.strip() or len(text) > 4_000
            ):
                raise ValueError("memory snapshot entry is malformed")
            aggregate_chars += len(text)
            if aggregate_chars > 256_000:
                raise ValueError("memory snapshot exceeds its aggregate text budget")
            tokens = _tokens(text)
            if not tokens:
                continue
            identifiers.append(memory_id)
            corpus.append(tokens)

        query_tokens = _tokens(query)
        if not query_tokens or not corpus:
            return []

        # Import lazily so the core remains dependency-free and local lexical
        # retrieval remains available when the optional extra is not installed.
        try:
            import bm25s
        except ImportError as exc:
            raise RuntimeError(
                "BM25 retrieval requires the optional 'memory-bm25' extra."
            ) from exc

        index = bm25s.BM25(method="lucene", k1=self.k1, b=self.b)
        index.index(corpus, show_progress=False)
        results = index.retrieve(
            [query_tokens], k=min(limit, len(corpus)), show_progress=False,
        )
        ranked = []
        for position, (document_id, score) in enumerate(
            zip(results.documents[0], results.scores[0])
        ):
            numeric = float(score)
            if not math.isfinite(numeric):
                raise RuntimeError("BM25 returned a non-finite relevance score")
            if numeric > 0:
                document_position = int(document_id)
                if not 0 <= document_position < len(identifiers):
                    raise RuntimeError("BM25 returned an out-of-range document identity")
                ranked.append((numeric, position, identifiers[document_position]))
        # BM25S already returns score order; stable sorting preserves its
        # deterministic order for equal scores.
        ranked.sort(key=lambda item: -item[0])
        selected = ranked[:limit]
        maximum = max((score for score, _, _ in selected), default=0.0)
        return [{"id": memory_id, "score": score / maximum if maximum > 0 else 0.0} for score, _, memory_id in selected]


__all__ = ["BM25MemoryRetriever"]
