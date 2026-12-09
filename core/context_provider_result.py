"""Typed boundary contract for Brain context providers.

Rendered context remains untrusted reference text. Structured claims travel
beside it as separately validated data and are reconciled only by explicit
application-supplied claim keys.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from core.structured_evidence import normalize_source_claims
from core.evidence_reconciliation import reconcile_evidence

_SOURCE = re.compile(r"[a-z][a-z0-9_]{0,63}")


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
        object.__setattr__(self, "claims", tuple(normalized_claims))
        if self.metadata is not None:
            if not isinstance(self.metadata, Mapping):
                raise TypeError("provider metadata must be a mapping")
            try:
                encoded = json.dumps(
                    dict(self.metadata), ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                )
                if len(encoded) > 8_192:
                    raise ValueError("provider metadata exceeds its size limit")
                copied = json.loads(encoded)
            except (TypeError, ValueError) as exc:
                raise ValueError("provider metadata must be bounded finite JSON") from exc
            object.__setattr__(self, "metadata", copied)


def reconcile_context_evidence(
    results: Sequence[ContextProviderResult],
    *,
    max_providers: int = 16,
    max_claims: int = 512,
) -> list[dict[str, Any]]:
    """Reconcile explicit claims across provider results without losing records.

    Provider order does not determine a winner. Duplicate provider identities
    are rejected because they make provenance ambiguous. Unstructured provider
    outputs contribute no claims and are otherwise unaffected.
    """
    if not isinstance(results, (list, tuple)):
        raise TypeError("provider results must be a list or tuple")
    if type(max_providers) is not int or not 1 <= max_providers <= 16:
        raise ValueError("max_providers must be between 1 and 16")
    if type(max_claims) is not int or not 1 <= max_claims <= 512:
        raise ValueError("max_claims must be between 1 and 512")
    if len(results) > max_providers:
        raise ValueError("provider result count exceeds its configured limit")
    sources: set[str] = set()
    claims: list[dict[str, Any]] = []
    for result in results:
        if not isinstance(result, ContextProviderResult):
            raise TypeError("provider results must use ContextProviderResult")
        if result.source in sources:
            raise ValueError("provider source identities must be unique")
        sources.add(result.source)
        if len(claims) + len(result.claims) > max_claims:
            raise ValueError("combined structured evidence exceeds its configured limit")
        claims.extend(dict(claim) for claim in result.claims)
    return reconcile_evidence(claims, max_records=max_claims) if claims else []


__all__ = ["ContextProviderResult", "reconcile_context_evidence"]
