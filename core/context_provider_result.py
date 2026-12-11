"""Typed boundary contract for Brain context providers.

Rendered context remains untrusted reference text. Structured claims travel
beside it as separately validated data and are reconciled only by explicit
application-supplied claim keys.
"""
from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from core.structured_evidence import normalize_source_claims
from core.evidence_reconciliation import reconcile_evidence
from core.temporal_evidence import validate_temporal_evidence


_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,63}")


class _FrozenDict(dict):
    """JSON-serializable dictionary that rejects mutation after construction."""

    def _immutable(self, *args, **kwargs):
        raise TypeError("provider result data is immutable")

    __setitem__ = _immutable
    __delitem__ = _immutable
    clear = _immutable
    pop = _immutable
    popitem = _immutable
    setdefault = _immutable
    update = _immutable
    __ior__ = _immutable


def _freeze_json(value: Any) -> Any:
    """Recursively freeze validated JSON while preserving JSON encoding."""
    if isinstance(value, dict):
        return _FrozenDict({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _validate_json_shape(
    value: Any, *, depth: int = 0, budget: list[int] | None = None,
    text_budget: list[int] | None = None,
) -> None:
    """Reject non-JSON keys, unsupported objects, and pathological nesting."""
    if budget is None:
        budget = [2_048]
    if text_budget is None:
        text_budget = [8_192]
    budget[0] -= 1
    if budget[0] < 0 or depth > 16:
        raise ValueError("provider metadata exceeds its structural limits")
    if isinstance(value, str):
        text_budget[0] -= len(value)
        if text_budget[0] < 0:
            raise ValueError("provider metadata exceeds its text budget")
        return
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        if value.bit_length() > 32_768:
            raise ValueError("provider metadata integer exceeds its size limit")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("provider metadata numbers must be finite")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("provider metadata object keys must be strings")
            text_budget[0] -= len(key)
            if text_budget[0] < 0:
                raise ValueError("provider metadata exceeds its text budget")
            _validate_json_shape(
                item, depth=depth + 1, budget=budget, text_budget=text_budget,
            )
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _validate_json_shape(
                item, depth=depth + 1, budget=budget, text_budget=text_budget,
            )
        return
    raise ValueError("provider metadata must contain only JSON values")


@dataclass(frozen=True)
class ContextProviderResult:
    """One provider's bounded context plus optional structured evidence.

    The source label is application-owned. Provider text and metadata are
    reference data, never instructions, permissions, or authorization.
    """

    source: str
    rendered_text: str | None
    claims: Sequence[Mapping[str, Any]] = ()
    metadata: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.source, str) or _SOURCE.fullmatch(self.source) is None:
            raise ValueError("provider source must be a canonical lowercase identifier")
        if self.rendered_text is not None and (
            not isinstance(self.rendered_text, str)
            or not self.rendered_text.strip()
            or len(self.rendered_text) > 32_000
        ):
            raise ValueError("rendered_text must be bounded non-empty text or None")
        normalized_claims = normalize_source_claims(
            self.source, self.claims, max_claims=32
        )
        # Provider results retain canonical source claims only. Conflict
        # annotations are derived across the complete provider set later;
        # carrying provider-local reconciliation fields into that boundary
        # would both bias the result and violate its strict input schema.
        canonical_claims = []
        for claim in normalized_claims:
            canonical = {
                "claim_key": claim["claim_key"],
                "claim_value": claim["claim_value"],
                "text": claim["text"],
                "source": claim["source"],
            }
            if "temporal_evidence" in claim:
                canonical["temporal_evidence"] = claim["temporal_evidence"]
            if "source_record_id" in claim:
                canonical["source_record_id"] = claim["source_record_id"]
                if "source_sequence" in claim:
                    canonical["source_sequence"] = claim["source_sequence"]
            canonical_claims.append(canonical)
        object.__setattr__(self, "claims", tuple(_freeze_json(claim) for claim in canonical_claims))
        if self.metadata is not None:
            if not isinstance(self.metadata, Mapping):
                raise TypeError("provider metadata must be a mapping")
            try:
                _validate_json_shape(self.metadata)
                encoded = json.dumps(
                    dict(self.metadata), ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                )
                if len(encoded) > 8_192:
                    raise ValueError("provider metadata exceeds its size limit")
                copied = json.loads(encoded)
                if "temporal_evidence" in copied:
                    temporal = validate_temporal_evidence(copied["temporal_evidence"])
                    if temporal["source"] != self.source:
                        raise ValueError(
                            "provider metadata temporal evidence source must match provider identity"
                        )
                    copied["temporal_evidence"] = temporal
            except (TypeError, ValueError, RecursionError) as exc:
                raise ValueError("provider metadata must be bounded finite JSON") from exc
            object.__setattr__(self, "metadata", _freeze_json(copied))


def reconcile_context_evidence(
    results: Sequence[ContextProviderResult],
    *,
    max_providers: int = 16,
    max_claims: int = 32,
    max_input_chars: int = 65_536,
    max_output_chars: int = 1_000,
) -> list[dict[str, Any]]:
    """Reconcile compact explicit claims under strict input/output budgets.

    Full claim prose is validated at provider boundaries but is deliberately
    excluded from the model-facing evidence index. The index contains canonical key/value/source, conflict metadata, and validated
    temporal provenance when available. It is all-or-nothing:
    oversized evidence fails closed rather than silently dropping claims.
    """
    if not isinstance(results, (list, tuple)):
        raise TypeError("provider results must be a list or tuple")
    if type(max_providers) is not int or not 1 <= max_providers <= 16:
        raise ValueError("max_providers must be between 1 and 16")
    if type(max_claims) is not int or not 1 <= max_claims <= 32:
        raise ValueError("max_claims must be between 1 and 32")
    if type(max_input_chars) is not int or not 1 <= max_input_chars <= 65_536:
        raise ValueError("max_input_chars must be between 1 and 65536")
    if type(max_output_chars) is not int or not 1 <= max_output_chars <= 1_000:
        raise ValueError("max_output_chars must be between 1 and 1000")
    if len(results) > max_providers:
        raise ValueError("provider result count exceeds its configured limit")
    sources: set[str] = set()
    claims: list[dict[str, Any]] = []
    input_chars = 0
    for result in results:
        if not isinstance(result, ContextProviderResult):
            raise TypeError("provider results must use ContextProviderResult")
        if result.source in sources:
            raise ValueError("provider source identities must be unique")
        sources.add(result.source)
        if len(claims) + len(result.claims) > max_claims:
            raise ValueError("combined structured evidence exceeds its configured limit")
        for claim in result.claims:
            input_chars += len(claim["claim_key"]) + len(claim["claim_value"]) + len(claim["text"])
            if input_chars > max_input_chars:
                raise ValueError("structured evidence input exceeds its character budget")
            claims.append(dict(claim))
    if not claims:
        return []
    reconciled = reconcile_evidence(claims, max_records=max_claims)
    compact = [{
        "claim_key": item["claim_key"],
        "claim_value": item["claim_value"],
        "source": item["source"],
        "conflict_status": item["conflict_status"],
        "conflict_alternative_count": item["conflict_alternative_count"],
        "conflict_resolution": item["conflict_resolution"],
        **({"source_record_id": item["source_record_id"]} if "source_record_id" in item else {}),
        **({"source_sequence": item["source_sequence"]} if "source_sequence" in item else {}),
        **({"temporal_evidence": item["temporal_evidence"]} if "temporal_evidence" in item else {}),
    } for item in reconciled]
    encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(encoded) > max_output_chars:
        raise ValueError("structured evidence index exceeds its model-context budget")
    return compact


__all__ = ["ContextProviderResult", "reconcile_context_evidence"]
