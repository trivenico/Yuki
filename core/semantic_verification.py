"""Strict contract for independent semantic evidence verification.

This module validates verifier output; it does not itself determine entailment.
A separately configured verifier must inspect the answer and evidence and return
one verdict per factual claim. Missing, malformed, or incomplete verdicts fail closed.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Callable

MAX_ANSWER_CHARS = 24_000
MAX_EVIDENCE_ITEMS = 32
MAX_VERDICTS = 64
MAX_CLAIM_CHARS = 2_000
MAX_EVIDENCE_REFS_PER_CLAIM = 8
_ALLOWED_VERDICTS = {"supported", "unsupported", "uncertain"}


class SemanticVerificationError(ValueError):
    """Raised when independent verification is missing or malformed."""


def validate_semantic_verification(
    answer: str,
    evidence: Sequence[Mapping[str, Any]],
    verifier_result: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate a complete, bounded verifier report against supplied evidence.

    Evidence references are zero-based indices into the exact evidence sequence.
    The verifier must attest exhaustive factual-claim coverage and report no
    omissions. Every reported claim must quote text present in the answer and cite
    at least one supplied evidence record. Unsupported or uncertain claims invalidate
    the answer. This checks report integrity, not whether the verifier reasoned
    correctly; verifier independence and model quality remain deployment concerns.
    """
    if not isinstance(answer, str) or not answer.strip() or len(answer) > MAX_ANSWER_CHARS:
        raise SemanticVerificationError("answer must be bounded non-empty text")
    if not isinstance(evidence, (list, tuple)) or len(evidence) > MAX_EVIDENCE_ITEMS:
        raise SemanticVerificationError("evidence must be a bounded sequence")
    if not isinstance(verifier_result, Mapping):
        raise SemanticVerificationError("verifier result must be a mapping")
    if verifier_result.get("schema_version") != 1:
        raise SemanticVerificationError("unsupported verifier schema version")
    if verifier_result.get("coverage_complete") is not True:
        raise SemanticVerificationError("verifier did not attest complete factual-claim coverage")
    omitted = verifier_result.get("omitted_claims", [])
    if not isinstance(omitted, (list, tuple)) or omitted:
        raise SemanticVerificationError("verifier reported omitted factual claims")
    if verifier_result.get("coverage_complete") is not True:
        raise SemanticVerificationError("verifier did not attest complete factual-claim coverage")
    omitted = verifier_result.get("omitted_claims", [])
    if not isinstance(omitted, (list, tuple)) or omitted:
        raise SemanticVerificationError("verifier reported omitted factual claims")
    verdicts = verifier_result.get("claims")
    if not isinstance(verdicts, (list, tuple)) or not 1 <= len(verdicts) <= MAX_VERDICTS:
        raise SemanticVerificationError("verifier must report a bounded non-empty claim list")

    normalized = []
    seen = set()
    for item in verdicts:
        if not isinstance(item, Mapping):
            raise SemanticVerificationError("each verifier claim must be a mapping")
        claim = item.get("claim")
        verdict = item.get("verdict")
        refs = item.get("evidence_refs")
        if (
            not isinstance(claim, str) or not claim.strip()
            or len(claim) > MAX_CLAIM_CHARS or claim.strip() != claim
            or claim.casefold() not in answer.casefold()
            or verdict not in _ALLOWED_VERDICTS
            or not isinstance(refs, (list, tuple))
            or not 1 <= len(refs) <= MAX_EVIDENCE_REFS_PER_CLAIM
        ):
            raise SemanticVerificationError("verifier claim is malformed or not anchored in the answer")
        if claim.casefold() in seen:
            raise SemanticVerificationError("duplicate verifier claim")
        seen.add(claim.casefold())
        if any(type(ref) is not int or ref < 0 or ref >= len(evidence) for ref in refs):
            raise SemanticVerificationError("verifier referenced evidence outside the supplied index")
        normalized.append({
            "claim": claim,
            "verdict": verdict,
            "evidence_refs": list(dict.fromkeys(refs)),
        })

    unsupported = [item for item in normalized if item["verdict"] == "unsupported"]
    uncertain = [item for item in normalized if item["verdict"] == "uncertain"]
    return {
        "valid": not unsupported and not uncertain,
        "claim_count": len(normalized),
        "supported_count": sum(item["verdict"] == "supported" for item in normalized),
        "unsupported_claims": [item["claim"] for item in unsupported],
        "uncertain_claims": [item["claim"] for item in uncertain],
        "claims": normalized,
        "semantic_entailment_verified": not unsupported and not uncertain,
        "verification_scope": "verifier_report_integrity_only",
    }


def run_semantic_verifier(
    verifier: Callable[[str, Sequence[Mapping[str, Any]]], Mapping[str, Any]] | None,
    answer: str,
    evidence: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Run an explicitly injected independent verifier, failing closed if absent."""
    if verifier is None or not callable(verifier):
        raise SemanticVerificationError("no independent semantic verifier is configured")
    if len(evidence) == 0:
        return {
            "valid": True,
            "claim_count": 0,
            "supported_count": 0,
            "unsupported_claims": [],
            "uncertain_claims": [],
            "claims": [],
            "semantic_entailment_verified": False,
            "verification_scope": "no_structured_evidence",
        }
    result = verifier(answer, evidence)
    return validate_semantic_verification(answer, evidence, result)


__all__ = [
    "SemanticVerificationError",
    "run_semantic_verifier",
    "validate_semantic_verification",
]
