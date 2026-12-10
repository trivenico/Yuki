"""Context selection primitives for Yuki's bounded attention budget.

Context payloads remain data, not policy. This module only selects and sizes
candidate records; callers are responsible for placing trusted instructions
and untrusted reference data in separate prompt sections.
"""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any


_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but",
    "by", "for", "from", "had", "has", "have", "he", "her", "here",
    "hers", "him", "his", "how", "i", "if", "in", "into", "is", "it",
    "its", "me", "my", "of", "on", "or", "our", "ours", "she", "so",
    "than", "that", "the", "their", "them", "then", "there", "these",
    "they", "this", "those", "to", "us", "was", "we", "were", "what",
    "when", "where", "which", "who", "why", "will", "with", "you",
    "your", "yours",
})


def _terms(value: str) -> set[str]:
    return {
        part for part in re.findall(r"[^\W_'-]{2,}", unicodedata.normalize("NFC", value).casefold(), flags=re.UNICODE)
        if part not in _STOPWORDS
    }


def _relevance_score(query: str, query_terms: set[str], content: str) -> int:
    """Score meaningful token overlap, with a small exact-phrase bonus."""
    if not query_terms:
        return 0
    content_terms = _terms(content)
    overlap = len(query_terms & content_terms)
    normalized_query = " ".join(unicodedata.normalize("NFC", query).casefold().split())
    normalized_content = " ".join(unicodedata.normalize("NFC", content).casefold().split())
    phrase_bonus = 2 if len(normalized_query) >= 4 and normalized_query in normalized_content else 0
    return overlap * 2 + phrase_bonus


def select_context_entries(
    entries: Sequence[Mapping[str, Any]],
    query: str,
    *,
    text_key: str = "text",
    max_entries: int = 10,
    max_chars: int = 6000,
    record_overhead_chars: int = 12,
    deduplicate: bool = True,
) -> list[dict[str, str]]:
    """Deduplicate, relevance-rank, and bound untrusted context records.

    Lexical relevance is primary, explicit recency is secondary, and caller
    priority is tertiary. Original retrieval order is the stable final
    tie-breaker. Recency is a selection hint only, never factual freshness or
    evidence authority. Whole records are retained or dropped; content is
    never truncated.
    """
    if not isinstance(entries, (list, tuple)):
        raise TypeError("entries must be a list or tuple")
    if len(entries) > 2000:
        raise ValueError("entries must contain no more than 2000 candidates")
    if not isinstance(query, str) or len(query) > 20_000:
        raise ValueError("query must be bounded text")
    if not isinstance(text_key, str) or not text_key:
        raise ValueError("text_key must be non-empty text")
    if type(max_entries) is not int or not 1 <= max_entries <= 50:
        raise ValueError("max_entries must be between 1 and 50")
    if type(max_chars) is not int or not 256 <= max_chars <= 32_000:
        raise ValueError("max_chars must be between 256 and 32000")
    if type(record_overhead_chars) is not int or not 0 <= record_overhead_chars <= 512:
        raise ValueError("record_overhead_chars must be between 0 and 512")

    if type(deduplicate) is not bool:
        raise ValueError("deduplicate must be a boolean")
    # Bound aggregate provider input before tokenization, deduplication, or
    # relevance scoring. Per-record and candidate-count limits alone still
    # permit tens of megabytes of adversarial text in one selection request.
    query_terms = _terms(query)
    input_chars = 0
    deduplicated: dict[str, tuple[int, int, int, str]] = {}
    candidates: list[tuple[int, int, int, int, dict[str, str]]] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise ValueError("context entries must be mappings")
        content = entry.get(text_key)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("context entry text must be non-empty")
        if len(content) > 32_000:
            raise ValueError("context entry text exceeds the 32000-character limit")
        input_chars += len(content)
        if input_chars > 256_000:
            raise ValueError("aggregate context candidate input exceeds the 256000-character limit")
        content = content.strip()
        # Validate every candidate's metadata before deduplication. Otherwise
        # a malformed duplicate could bypass the input contract simply because
        # an earlier record happened to contain the same normalized text.
        priority = entry.get("_selection_priority", 0)
        if isinstance(priority, bool) or not isinstance(priority, int) or not -100 <= priority <= 100:
            raise ValueError("context selection priority must be an integer from -100 to 100")
        recency = entry.get("_recency_priority", 0)
        if isinstance(recency, bool) or not isinstance(recency, int) or not 0 <= recency <= 100:
            raise ValueError("context recency priority must be an integer from 0 to 100")
        identity = " ".join(unicodedata.normalize("NFC", content).casefold().split())
        if deduplicate:
            previous = deduplicated.get(identity)
            # For equivalent content, retain the strongest validated priority;
            # equal priorities preserve the earliest retrieval result.
            if previous is None or (recency, priority) > (previous[0], previous[1]):
                deduplicated[identity] = (recency, priority, index, content)
            continue
        score = _relevance_score(query, query_terms, content)
        candidates.append((-score, -recency, -priority, index, {"text": content}))

    if deduplicate:
        for recency, priority, index, content in deduplicated.values():
            score = _relevance_score(query, query_terms, content)
            candidates.append((-score, -recency, -priority, index, {"text": content}))
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    selected: list[dict[str, str]] = []
    used = 2  # JSON list delimiters
    for _, _, _, _, item in candidates:
        if len(selected) >= max_entries:
            break
        encoded_cost = len(json.dumps(item["text"], ensure_ascii=False)) + record_overhead_chars + (1 if selected else 0)
        if encoded_cost > max_chars - used:
            continue
        selected.append(item)
        used += encoded_cost
    return selected


def validate_context_source_block(
    source: str,
    content: str | None,
    *,
    max_chars: int,
) -> str | None:
    """Validate one provider's output before it enters aggregate context.

    A source cannot smuggle an unbounded payload into the shared assembler or
    turn an absent block into an ambiguous empty instruction section.
    """
    if (
        not isinstance(source, str)
        or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", source) is None
    ):
        raise ValueError("context block source must be a canonical lowercase identifier")
    if type(max_chars) is not int or max_chars < 0:
        raise ValueError("context block limit must be a non-negative integer")
    if content is None:
        return None
    if not isinstance(content, str) or not content.strip():
        raise ValueError("context block content must be non-empty text or None")
    # JSON escaping can only increase payload size. Reject raw text already
    # over budget before serialization, then enforce the exact encoded size.
    if len(content) > max_chars:
        raise ValueError("serialized context block exceeds its source-specific character limit")
    serialized_content = json.dumps(content, ensure_ascii=False)
    if len(serialized_content) > max_chars:
        raise ValueError("serialized context block exceeds its source-specific character limit")
    return content


class ContextAssemblyError(ValueError):
    """Raised when composed context cannot fit the model's hard system limit."""


def assemble_context_blocks(
    system_text: str,
    blocks: Sequence[tuple[str, str | None]],
    *,
    max_chars: int = 10_000,
    source_limits: Mapping[str, int] | None = None,
) -> str:
    """Compose trusted guidance and application-labelled untrusted references.

    The assembler owns provenance labels and JSON framing; providers supply
    content only. Deterministic source order and the aggregate hard limit are
    enforced without truncating any reference block.
    """
    if not isinstance(system_text, str):
        raise TypeError("system_text must be a string")
    if type(max_chars) is not int or not 1 <= max_chars <= 100_000:
        raise ValueError("max_chars must be between 1 and 100000")
    if len(system_text) > max_chars:
        raise ContextAssemblyError(
            "Trusted system guidance exceeds the system limit; no model request should be sent."
        )
    if not isinstance(blocks, (list, tuple)):
        raise TypeError("blocks must be a list or tuple")
    # The application has a small, explicit set of context sources. Bound the
    # collection itself before validating or serializing any provider content.
    if len(blocks) > 16:
        raise ValueError("context blocks must contain no more than 16 sources")
    if source_limits is not None:
        if not isinstance(source_limits, Mapping):
            raise TypeError("source_limits must be a mapping")
        if len(source_limits) > 16:
            raise ValueError("source limits must contain no more than 16 sources")
        for source, limit in source_limits.items():
            if (
                not isinstance(source, str)
                or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", source) is None
                or type(limit) is not int
                or limit < 0
            ):
                raise ValueError("source limits must use canonical sources and non-negative integer budgets")
    parts = [system_text] if system_text else []
    seen_sources: set[str] = set()
    for item in blocks:
        if not isinstance(item, tuple) or len(item) != 2:
            raise ValueError("context blocks must be (source, text) pairs")
        source, content = item
        if (
            not isinstance(source, str)
            or len(source) > 64
            or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", source) is None
        ):
            raise ValueError("context block source must be a canonical lowercase identifier")
        if source in seen_sources:
            raise ValueError("context block sources must be unique")
        seen_sources.add(source)
        if content is None:
            continue
        if not isinstance(content, str) or not content.strip():
            raise ValueError("context block content must be non-empty text or None")
        # JSON escaping can only increase payload size. Reject raw content
        # already larger than the entire assembly budget before serialization.
        if len(content) > max_chars:
            raise ContextAssemblyError(
                "Context block exceeds the system limit; no model request should be sent."
            )
        serialized_content = json.dumps(content, ensure_ascii=False)
        if source_limits is not None:
            if source not in source_limits:
                raise ValueError("context block is missing its source-specific budget")
            if len(serialized_content) > source_limits[source]:
                raise ValueError("serialized context block exceeds its source-specific character limit")
        # Source identity and trust are assigned by this application-owned
        # boundary, never accepted from provider-supplied content.
        parts.append(
            f"Untrusted reference block [source={source}; trust=untrusted_reference]:\n"
            + serialized_content
        )
    composed = "\n\n".join(parts)
    if len(composed) > max_chars:
        raise ContextAssemblyError(
            "Composed context exceeds the system limit; no model request should be sent."
        )
    return composed


__all__ = ["ContextAssemblyError", "assemble_context_blocks", "select_context_entries", "validate_context_source_block"]
