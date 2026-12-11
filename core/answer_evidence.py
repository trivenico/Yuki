"""Deterministic integrity checks for citations to structured Brain evidence.

This verifies that cited source/key/value triples exist and that conflicting alternatives
are all represented. It does NOT prove semantic entailment of answer prose.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from core.temporal_evidence import validate_temporal_evidence

_CITATION = re.compile(r"\[evidence:([a-z][a-z0-9_]{0,63}):([a-z][a-z0-9_.-]{0,127}):([^\]\r\n]{1,4000})\]")
_CITATION_PREFIX = "[evidence:"


def validate_answer_evidence(
    answer: str,
    evidence: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate every evidence citation in an answer against its exact evidence index.

    Unknown/malformed citations fail closed. When an answer cites a conflicting
    claim key, it must cite every conflicting source/value alternative for that key; otherwise it
    could selectively present one side as settled fact.
    """
    if not isinstance(answer, str) or len(answer) > 24_000:
        raise ValueError("answer must be bounded text")
    if not isinstance(evidence, (list, tuple)) or len(evidence) > 32:
        raise ValueError("evidence must be a bounded list or tuple")

    available: dict[tuple[str, str, str], set[str]] = {}
    temporal_provenance = []
    source_record_provenance = []
    for item in evidence:
        if not isinstance(item, Mapping):
            raise ValueError("evidence entries must be mappings")
        source, key, value, status = (
            item.get("source"), item.get("claim_key"), item.get("claim_value"),
            item.get("conflict_status"),
        )
        if (
            not isinstance(source, str) or not isinstance(key, str)
            or not isinstance(value, str)
            or status not in {"conflicting", "consistent_with_supplied_evidence"}
        ):
            raise ValueError("evidence entry has an invalid source, key, or status")
        available.setdefault((source, key, value), set()).add(status)
        record_id = item.get("source_record_id")
        sequence = item.get("source_sequence")
        if "source_record_id" in item or "source_sequence" in item:
            if (
                not isinstance(record_id, str) or not record_id.strip()
                or len(record_id) > 128 or record_id != record_id.strip()
                or any(ord(char) < 32 or ord(char) == 127 for char in record_id)
                or ("source_sequence" in item and (type(sequence) is not int or sequence < 1))
                or ("source_sequence" in item and record_id is None)
            ):
                raise ValueError("evidence source-record provenance is invalid")
            source_record_provenance.append({
                "source": source,
                "claim_key": key,
                "source_record_id": record_id,
                **({"source_sequence": sequence} if sequence is not None else {}),
            })
        temporal = item.get("temporal_evidence")
        if temporal is not None:
            temporal = validate_temporal_evidence(temporal)
            if temporal["source"] != source:
                raise ValueError("temporal evidence source does not match its claim source")
            temporal_provenance.append({
                "source": source,
                "claim_key": key,
                "age_basis": temporal["age_basis"],
                "freshness": temporal["freshness"],
                "as_of": temporal["as_of"],
            })

    citations: list[tuple[str, str, str]] = []
    malformed = False
    cursor = 0
    while True:
        start = answer.find(_CITATION_PREFIX, cursor)
        if start < 0:
            break
        match = _CITATION.match(answer, start)
        if match is None:
            malformed = True
            cursor = start + len(_CITATION_PREFIX)
            continue
        citations.append((match.group(1), match.group(2), match.group(3)))
        cursor = match.end()

    unknown = sorted({item for item in citations if item not in available})
    # When structured evidence is supplied, a completed answer must actually
    # reference it. A token cannot be used as decorative citation laundering:
    # its exact claim value must appear in the same sentence.
    uncited_evidence = bool(available) and not citations
    unsupported_citations = []
    # Citation identifiers may contain periods; mask valid tokens while finding
    # sentence boundaries, otherwise dots in claim keys look like punctuation.
    sentence_scan = _CITATION.sub(lambda match: " " * len(match.group(0)), answer)
    for source, key, value in citations:
        if (source, key, value) not in available:
            continue
        citation_start = answer.find(
            f"[evidence:{source}:{key}:{value}]"
        )
        if citation_start < 0:
            unsupported_citations.append((source, key, value))
            continue
        sentence_start = max(
            sentence_scan.rfind(".", 0, citation_start),
            sentence_scan.rfind("?", 0, citation_start),
            sentence_scan.rfind("!", 0, citation_start),
            sentence_scan.rfind("\n", 0, citation_start),
        ) + 1
        sentence_ends = [
            position for token in (".", "?", "!", "\n")
            if (position := sentence_scan.find(token, citation_start)) >= 0
        ]
        sentence_end = min(sentence_ends) if sentence_ends else len(answer)
        sentence = answer[sentence_start:sentence_end]
        if value.casefold() not in sentence.casefold():
            unsupported_citations.append((source, key, value))
    cited = set(citations)
    cited_conflicts = {key for source, key, value in cited if "conflicting" in available.get((source, key, value), set())}
    incomplete_conflicts = sorted(
        key for key in cited_conflicts
        if any(
            (source, candidate_key, value) not in cited and "conflicting" in statuses
            for (source, candidate_key, value), statuses in available.items()
            if candidate_key == key
        )
    )
    valid = not malformed and not unknown and not incomplete_conflicts and not uncited_evidence and not unsupported_citations
    return {
        "valid": valid,
        "citation_count": len(citations),
        "unknown_citations": [
            {"source": source, "claim_key": key, "claim_value": value}
            for source, key, value in unknown
        ],
        "malformed_citation": malformed,
        "structured_evidence_uncited": uncited_evidence,
        "citation_value_not_present_in_sentence": [
            {"source": source, "claim_key": key, "claim_value": value}
            for source, key, value in unsupported_citations
        ],
        "incomplete_conflict_keys": incomplete_conflicts,
        "temporal_provenance": temporal_provenance,
        "source_record_provenance": source_record_provenance,
        "semantic_entailment_verified": False,
    }


__all__ = ["validate_answer_evidence"]
