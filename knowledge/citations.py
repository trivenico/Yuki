"""Presentation-safe citation contracts for Knowledge Core retrieval results.

The repository remains responsible for authorization and source verification.
This module only converts already-authorized result metadata into a bounded,
stable citation context for answer-generation and UI adapters.
"""
from __future__ import annotations

from pathlib import PurePosixPath
import hashlib
import unicodedata
import json
import re
from itertools import islice
from typing import Any, Iterable


_CITATION_FORMAT = "yuki-knowledge-citation-v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_CITATIONS = 20
_MAX_RESULTS_SCANNED = 200


class KnowledgeCitationError(ValueError):
    """A retrieval result cannot be represented as a trustworthy citation."""


def _required_text(result: dict[str, Any], field: str, maximum: int = 512) -> str:
    value = result.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
        raise KnowledgeCitationError(f"invalid_citation_{field}")
    return value


def _digest(result: dict[str, Any], field: str) -> str:
    value = _required_text(result, field, 64)
    if _SHA256.fullmatch(value) is None:
        raise KnowledgeCitationError(f"invalid_citation_{field}")
    return value


def _relative_source_path(value: str) -> str:
    if ("\\" in value or value.startswith("/")
            or any(unicodedata.category(char) in {"Cc", "Cf"} for char in value)):
        raise KnowledgeCitationError("invalid_citation_relative_path")
    path = PurePosixPath(value)
    if (path.is_absolute() or not path.parts or path.as_posix() != value
            or value.endswith("/")
            or any(part in {"", ".", ".."} for part in path.parts)):
        raise KnowledgeCitationError("invalid_citation_relative_path")
    return value


def build_knowledge_citation_context(
    results: Iterable[dict[str, Any]], *, limit: int = 10,
) -> dict[str, Any]:
    """Build deterministic, bounded citation metadata from verified search results.

    This function does not authorize access, fetch source files, or prove that
    supplied dictionaries came from the repository. Call it only with results
    returned by KnowledgeGenerationRepository.search_published in the same
    trusted request. Invalid evidence fails closed instead of being silently
    converted into a citation.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_CITATIONS:
        raise KnowledgeCitationError("invalid_citation_limit")
    if isinstance(results, (str, bytes, dict)):
        raise KnowledgeCitationError("invalid_citation_results")

    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for result in islice(results, _MAX_RESULTS_SCANNED):
        if not isinstance(result, dict):
            raise KnowledgeCitationError("invalid_citation_result")
        if result.get("citation_format") != _CITATION_FORMAT:
            raise KnowledgeCitationError("unsupported_citation_format")
        citation_id = _digest(result, "citation_id")
        source_path = _relative_source_path(_required_text(result, "relative_path", 1024))
        source_id = _required_text(result, "source_id")
        generation_id = _required_text(result, "generation_id")
        content_sha256 = _digest(result, "content_sha256")
        chunk_id = _required_text(result, "chunk_id")
        chunk_sha256 = _digest(result, "chunk_sha256")
        parser_id = _required_text(result, "parser_id")
        parser_version = _required_text(result, "parser_version")
        chunker_id = _required_text(result, "chunker_id")
        chunker_version = _required_text(result, "chunker_version")
        ordinal = result.get("chunk_ordinal")
        byte_start = result.get("byte_start")
        byte_end = result.get("byte_end")
        for value, field in (
            (ordinal, "chunk_ordinal"), (byte_start, "byte_start"), (byte_end, "byte_end")
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise KnowledgeCitationError(f"invalid_citation_{field}")
        if byte_end <= byte_start:
            raise KnowledgeCitationError("invalid_citation_byte_range")
        canonical_identity = {
            "format": _CITATION_FORMAT,
            "source_id": source_id,
            "generation_id": generation_id,
            "content_sha256": content_sha256,
            "chunk_id": chunk_id,
            "chunk_sha256": chunk_sha256,
            "byte_start": byte_start,
            "byte_end": byte_end,
        }
        expected_id = hashlib.sha256(json.dumps(
            canonical_identity, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")).hexdigest()
        if citation_id != expected_id:
            raise KnowledgeCitationError("citation_identity_mismatch")
        if citation_id in seen:
            continue

        citations.append({
            "reference": f"[K{len(citations) + 1}]",
            "citation_id": citation_id,
            "source_id": source_id,
            "source": source_path,
            "generation_id": generation_id,
            "content_sha256": content_sha256,
            "chunk_id": chunk_id,
            "chunk_sha256": chunk_sha256,
            "chunk_ordinal": ordinal,
            "byte_start": byte_start,
            "byte_end": byte_end,
            "parser_id": parser_id,
            "parser_version": parser_version,
            "chunker_id": chunker_id,
            "chunker_version": chunker_version,
        })
        seen.add(citation_id)
        if len(citations) >= limit:
            break

    lines = []
    for item in citations:
        # Escape Markdown metacharacters so filenames cannot create links,
        # formatting, or raw HTML in the rendered footnote.
        source = re.sub(r"([\\`*_{}\[\]()#+.!|>~<>-])", r"\\\1", item["source"])
        lines.append(
            f'{item["reference"]} {source} '
            f'(chunk {item["chunk_ordinal"]}, bytes {item["byte_start"]}-{item["byte_end"]}; '
            f'citation {item["citation_id"]})'
        )
    return {
        "citation_format": _CITATION_FORMAT,
        "citations": citations,
        "footnotes": "\n".join(lines),
    }
