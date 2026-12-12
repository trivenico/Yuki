"""Strict contract for independent semantic evidence verification.

This module validates verifier output; it does not itself determine entailment.
A separately configured verifier must inspect the answer and evidence and return
one verdict per factual claim. Missing, malformed, or incomplete verdicts fail closed.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any, Callable

MAX_ANSWER_CHARS = 24_000
MAX_EVIDENCE_ITEMS = 32
MAX_VERDICTS = 64
MAX_CLAIM_CHARS = 2_000
MAX_EVIDENCE_REFS_PER_CLAIM = 8
_ALLOWED_VERDICTS = {"supported", "unsupported", "uncertain"}
# Conservative deterministic coverage signals. This is a structural backstop,
# not a complete natural-language claim parser.
_FACTUAL_PREDICATE = re.compile(
    r"\b(?:is|are|was|were|be|been|being|has|have|had|contains?|includes?|"
    r"supports?|requires?|uses?|runs?|serves?|provides?|offers?|costs?|"
    r"equals?|increased?|decreased?|grew|fell|reached|occurred|launched|"
    r"released|created|added|removed|located|based|founded|built|"
    r"will|would|can|could|should|must|may|might)\b",
    re.IGNORECASE,
)
_FACTUAL_VALUE = re.compile(
    r"(?:\d|%|[$€£]|https?://|\b(?:19|20)\d{2}\b|\b(?:Jan(?:uary)?|"
    r"Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b)",
    re.IGNORECASE,
)


def extract_factual_coverage_units(answer: str) -> list[str]:
    """Extract conservative sentence/list/table units requiring a verifier verdict.

    Units are split at sentence boundaries, semicolons, list boundaries and
    table-cell separators. Units with a factual predicate or explicit numeric,
    date, currency, percentage, or URL signal are retained. This deliberately
    errs toward extra review; it is not a full semantic parser.
    """
    if not isinstance(answer, str) or len(answer) > MAX_ANSWER_CHARS:
        raise SemanticVerificationError("answer exceeds deterministic coverage limits")
    units = []
    for line in answer.splitlines():
        line = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+|>\s*)", "", line).strip()
        if not line or re.fullmatch(r"[-|: ]+", line):
            continue
        # Markdown table rows contain independent factual cells. Keep the row
        # and cells so a single quoted cell cannot mask an omitted sibling.
        pieces = [line]
        if "|" in line:
            pieces = [part.strip() for part in line.strip("|").split("|") if part.strip()]
        for piece in pieces:
            for sentence in re.split(r"(?<=[.!?])\s+|;\s*", piece):
                candidate = sentence.strip(" \t-*")
                # Split compound clauses only when both sides independently
                # contain factual signals; avoid splitting ordinary noun lists.
                clauses = re.split(r"\s+(?:and|but|whereas|while)\s+", candidate, flags=re.IGNORECASE)
                if len(clauses) > 1 and all(
                    _FACTUAL_PREDICATE.search(part) or _FACTUAL_VALUE.search(part)
                    for part in clauses
                ):
                    candidates = [part.strip() for part in clauses]
                else:
                    candidates = [candidate]
                for factual_unit in candidates:
                    if len(factual_unit) < 12 and not _FACTUAL_VALUE.search(factual_unit):
                        continue
                    if _FACTUAL_PREDICATE.search(factual_unit) or _FACTUAL_VALUE.search(factual_unit):
                        units.append(factual_unit)
    # Stable de-duplication without losing order.
    seen = set()
    return [unit for unit in units if not (unit.casefold() in seen or seen.add(unit.casefold()))]


def _validate_deterministic_claim_coverage(answer: str, claims: Sequence[Mapping[str, Any]]) -> None:
    """Require every detected factual unit to overlap an explicitly quoted claim."""
    claim_texts = [item["claim"].casefold() for item in claims]
    missing = []
    for unit in extract_factual_coverage_units(answer):
        normalized = unit.casefold()
        # A broad claim spanning multiple factual units must not count as
        # coverage for each unit. Require a reported claim to be contained
        # within this individual unit; this preserves exact answer anchoring
        # while preventing one compound quote from masking unreviewed clauses.
        if not any(claim in normalized for claim in claim_texts):
            missing.append(unit)
    if missing:
        raise SemanticVerificationError(
            "deterministic factual-unit coverage found unreviewed answer content"
        )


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
    if set(verifier_result) != {
        "schema_version", "coverage_complete", "omitted_claims", "claims",
    }:
        raise SemanticVerificationError("verifier report fields do not match the supported schema")
    if verifier_result.get("schema_version") != 1:
        raise SemanticVerificationError("unsupported verifier schema version")
    if verifier_result.get("coverage_complete") is not True:
        raise SemanticVerificationError("verifier did not attest complete factual-claim coverage")
    if "omitted_claims" not in verifier_result:
        raise SemanticVerificationError("verifier report must explicitly enumerate omitted claims")
    omitted = verifier_result["omitted_claims"]
    if (
        not isinstance(omitted, (list, tuple))
        or len(omitted) > MAX_VERDICTS
        or any(not isinstance(item, str) or not item.strip() or len(item) > MAX_CLAIM_CHARS
               for item in omitted)
        or omitted
    ):
        raise SemanticVerificationError("verifier reported invalid or omitted factual claims")
    verdicts = verifier_result.get("claims")
    if not isinstance(verdicts, (list, tuple)) or not 1 <= len(verdicts) <= MAX_VERDICTS:
        raise SemanticVerificationError("verifier must report a bounded non-empty claim list")

    normalized = []
    seen = set()
    for item in verdicts:
        if not isinstance(item, Mapping):
            raise SemanticVerificationError("each verifier claim must be a mapping")
        if set(item) != {"claim", "verdict", "evidence_refs"}:
            raise SemanticVerificationError("verifier claim fields do not match the supported schema")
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

    # Operator-confirmed recovery is not proof that a specialist handler
    # executed a step. Enforce explicit recovery wording whenever a factual
    # claim refers to a recovered step, even if the verifier cites the broader
    # task-result excerpt instead of the dedicated step evidence record.
    recovered_steps_by_task: dict[str, set[str]] = {}
    for evidence_item in evidence:
        if (
            isinstance(evidence_item, Mapping)
            and evidence_item.get("kind") == "task_plan_step_result"
            and evidence_item.get("origin") == "operator_recovery"
            and isinstance(evidence_item.get("source_record_id"), str)
            and isinstance(evidence_item.get("step_id"), str)
        ):
            recovered_steps_by_task.setdefault(
                evidence_item["source_record_id"], set()
            ).add(evidence_item["step_id"].casefold())
    if recovered_steps_by_task:
        for claim_item in normalized:
            claim_folded = claim_item["claim"].casefold()
            refers_to_recovered_step = False
            for task_id, step_ids in recovered_steps_by_task.items():
                task_is_cited = any(
                    isinstance(evidence[ref], Mapping)
                    and evidence[ref].get("source_record_id") == task_id
                    for ref in claim_item["evidence_refs"]
                )
                if task_is_cited and any(
                    re.search(r"(?<![\\w-])" + re.escape(step_id) + r"(?![\\w-])", claim_folded)
                    for step_id in step_ids
                ):
                    refers_to_recovered_step = True
                    break
            if refers_to_recovered_step and not any(
                phrase in claim_folded
                for phrase in ("operator-confirmed", "operator confirmed")
            ):
                claim_item["verdict"] = "uncertain"

    # Task execution output is evidence of what a handler returned, not
    # independent proof that the returned proposition is true. Require explicit
    # attribution whenever a claim relies on task-result records. Operator-
    # confirmed recovery wording is a separate, explicit provenance statement.
    attribution_phrases = {
        "task_result": (
            "task result", "task output", "task reported", "task returned",
            "according to the task", "execution result", "specialist reported",
            "operator-confirmed", "operator confirmed",
        ),
        "task_plan_step_result": (
            "task result", "task output", "step result", "step output",
            "according to the task", "operator-confirmed", "operator confirmed",
        ),
        "owner_memory": (
            "saved memory", "stored memory", "memory record", "saved note",
            "according to memory", "memory says", "memory records",
        ),
        "working_memory": (
            "working memory", "working note", "scratchpad", "working record",
            "according to the working note",
        ),
        "conversation_continuity": (
            "you previously said", "you said earlier", "earlier message",
            "conversation history", "previously stated", "you mentioned",
        ),
        "workspace_knowledge": (
            "document states", "document reports", "file states", "file reports",
            "according to the document", "according to the file",
            "retrieved source", "workspace source", "the source states",
        ),
    }
    for claim_item in normalized:
        # Keep attribution requirements separate by provider source. A claim
        # citing multiple source classes must name every class; satisfying one
        # source must not mask an unattributed second source.
        required_phrase_groups: dict[str, tuple[str, ...]] = {}
        for ref in claim_item["evidence_refs"]:
            item = evidence[ref]
            if not isinstance(item, Mapping):
                continue
            # Structured claims carry the provider identity in source.
            # Retrieved passages carry it separately because source is their
            # document identity, not the provider boundary.
            provider_source = item.get("provider_source", item.get("source"))
            phrases = attribution_phrases.get(provider_source)
            if phrases is not None:
                required_phrase_groups[provider_source] = phrases
        claim_text = claim_item["claim"].casefold()
        if any(
            not any(phrase in claim_text for phrase in phrases)
            for phrases in required_phrase_groups.values()
        ):
            claim_item["verdict"] = "uncertain"

    # A verifier cannot treat a partial task-plan projection as complete
    # execution history. Claims citing that task's result envelope, step
    # records, or projection-status record become uncertain. Unrelated
    # workspace evidence remains eligible for normal verification.
    incomplete_task_ids = {
        item.get("source_record_id")
        for item in evidence
        if isinstance(item, Mapping)
        and item.get("kind") == "task_plan_projection_status"
        and item.get("complete") is not True
        and isinstance(item.get("source_record_id"), str)
    }
    if incomplete_task_ids:
        for claim_item in normalized:
            depends_on_incomplete_plan = any(
                isinstance(evidence[ref], Mapping)
                and evidence[ref].get("source_record_id") in incomplete_task_ids
                and evidence[ref].get("kind") in {
                    "source_excerpt", "task_plan_step_result",
                    "task_plan_projection_status",
                }
                for ref in claim_item["evidence_refs"]
            )
            if depends_on_incomplete_plan and claim_item["verdict"] == "supported":
                claim_item["verdict"] = "uncertain"

    _validate_deterministic_claim_coverage(answer, normalized)

    unsupported = [item for item in normalized if item["verdict"] == "unsupported"]
    uncertain = [item for item in normalized if item["verdict"] == "uncertain"]
    return {
        "valid": not unsupported and not uncertain,
        "claim_count": len(normalized),
        "supported_count": sum(item["verdict"] == "supported" for item in normalized),
        "unsupported_claims": [item["claim"] for item in unsupported],
        "uncertain_claims": [item["claim"] for item in uncertain],
        "claims": normalized,
        # A model-produced verdict is not independent proof of entailment.
        # This flag remains false until Yuki has a trusted, independently
        # checkable proof mechanism rather than a second model's assertion.
        "semantic_entailment_verified": False,
        "verifier_report_accepted": not unsupported and not uncertain,
        "verification_scope": "independent_model_report_integrity_only",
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
    "extract_factual_coverage_units",
]
