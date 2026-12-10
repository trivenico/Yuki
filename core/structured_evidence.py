"""Adapters for explicitly structured claims emitted by trusted application schemas.

No natural-language claim extraction occurs here. Claim identity is supplied by
the source record and is never inferred from prose, timestamps, or retrieval order.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from core.evidence_reconciliation import reconcile_evidence
from core.temporal_evidence import validate_temporal_evidence

_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,63}")

def normalize_source_claims(source: str, claims: Sequence[Mapping[str, Any]], *, max_claims: int = 32) -> list[dict[str, Any]]:
    """Validate an explicit provider claim list and attach its trusted source label."""
    if not isinstance(source, str) or _SOURCE.fullmatch(source) is None:
        raise ValueError("source must be a canonical bounded identifier")
    if type(max_claims) is not int or not 1 <= max_claims <= 32:
        raise ValueError("max_claims must be between 1 and 32")
    if not isinstance(claims, (list, tuple)) or len(claims) > max_claims:
        raise ValueError("claims must be a bounded list or tuple")
    normalized = []
    input_chars = 0
    for claim in claims:
        if not isinstance(claim, Mapping):
            raise ValueError("claims must contain mappings")
        if set(claim) - {"claim_key", "claim_value", "text", "temporal_evidence", "source_record_id", "source_sequence"}:
            raise ValueError("claim contains unsupported fields")
        claim_key = claim.get("claim_key")
        claim_value = claim.get("claim_value")
        claim_text = claim.get("text")
        if not all(isinstance(value, str) for value in (claim_key, claim_value, claim_text)):
            raise ValueError("claim key, value, and text must be strings")
        input_chars += len(claim_key) + len(claim_value) + len(claim_text)
        if isinstance(claim.get("source_record_id"), str):
            input_chars += len(claim["source_record_id"])
        if input_chars > 65_536:
            raise ValueError("provider claims exceed their aggregate character budget")
        item = {"claim_key": claim_key, "claim_value": claim_value, "text": claim_text, "source": source}
        if "source_record_id" in claim or "source_sequence" in claim:
            item["source_record_id"] = claim.get("source_record_id")
            if "source_sequence" in claim:
                item["source_sequence"] = claim["source_sequence"]
        if "temporal_evidence" in claim:
            temporal = validate_temporal_evidence(claim["temporal_evidence"])
            if temporal["source"] != source:
                raise ValueError("temporal_evidence source must match the trusted provider source")
            item["temporal_evidence"] = temporal
        normalized.append(item)
    return reconcile_evidence(normalized, max_records=max_claims) if normalized else []


__all__ = ["normalize_source_claims"]
