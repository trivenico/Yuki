"""Deterministic integrity checks for citations to structured Brain evidence.

This verifies that cited source/key/value triples exist and that conflicting alternatives
are all represented. It does NOT prove semantic entailment of answer prose.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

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
    valid = not malformed and not unknown and not incomplete_conflicts
    return {
        "valid": valid,
        "citation_count": len(citations),
        "unknown_citations": [
            {"source": source, "claim_key": key, "claim_value": value}
            for source, key, value in unknown
        ],
        "malformed_citation": malformed,
        "incomplete_conflict_keys": incomplete_conflicts,
        "semantic_entailment_verified": False,
    }


__all__ = ["validate_answer_evidence"]
