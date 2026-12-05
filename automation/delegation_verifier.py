"""Deterministic integrity checks for delegated-task evidence.

This verifier deliberately does not ask a language model to certify its own work.
It verifies only exact artifact digests supplied by a trusted acceptance contract.
A digest match proves artifact identity/integrity, not semantic correctness.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Callable, Literal

_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_MAX_CRITERIA = 20
_MAX_EVIDENCE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class EvidenceCriterion:
    """Owner/trusted-planner supplied exact-artifact acceptance criterion."""

    criterion_id: str
    evidence_ref: str
    expected_sha256: str
    acceptance_statement: str | None = None


@dataclass(frozen=True, slots=True)
class CriterionResult:
    criterion_id: str
    status: Literal["verified", "failed", "inconclusive"]
    evidence_ref: str
    observed_sha256: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class VerificationReport:
    status: Literal["verified", "failed", "inconclusive"]
    criteria: tuple[CriterionResult, ...]


class DelegationEvidenceVerifier:
    """Verify bounded evidence bytes against trusted, predeclared SHA-256 digests.

    The resolver is an injected trusted boundary. It must return the bytes for
    an approved evidence reference; this class performs no filesystem, network,
    shell, model, or tool access itself.
    """

    def __init__(self, resolve_evidence: Callable[[str], bytes]) -> None:
        if not callable(resolve_evidence):
            raise TypeError("resolve_evidence must be a trusted callable.")
        self.resolve_evidence = resolve_evidence

    @staticmethod
    def _validate(criteria: tuple[EvidenceCriterion, ...]) -> None:
        if not isinstance(criteria, tuple) or not 1 <= len(criteria) <= _MAX_CRITERIA:
            raise ValueError("criteria must be a tuple containing 1-20 items.")
        seen: set[str] = set()
        for item in criteria:
            if not isinstance(item, EvidenceCriterion):
                raise TypeError("each criterion must be an EvidenceCriterion.")
            if not isinstance(item.criterion_id, str) or not _ID.fullmatch(item.criterion_id):
                raise ValueError("criterion IDs must be bounded identifiers.")
            if item.criterion_id in seen:
                raise ValueError("criterion IDs must be unique.")
            seen.add(item.criterion_id)
            if not isinstance(item.evidence_ref, str) or not _ID.fullmatch(item.evidence_ref):
                raise ValueError("evidence references must be bounded identifiers.")
            if not isinstance(item.expected_sha256, str) or not _SHA256.fullmatch(item.expected_sha256):
                raise ValueError("expected_sha256 must be a lowercase SHA-256 digest.")
            statement = item.acceptance_statement
            if statement is not None and (
                not isinstance(statement, str) or not statement.strip()
                or len(statement) > 1000 or "\x00" in statement
                or any(ord(char) < 32 and char not in "\n\t" for char in statement)
            ):
                raise ValueError("acceptance_statement must be bounded plain text.")

    def verify(self, criteria: tuple[EvidenceCriterion, ...]) -> VerificationReport:
        """Return verified only when every required artifact matches its digest."""
        self._validate(criteria)
        results: list[CriterionResult] = []
        for item in criteria:
            try:
                content = self.resolve_evidence(item.evidence_ref)
            except Exception:
                results.append(CriterionResult(
                    item.criterion_id, "inconclusive", item.evidence_ref, None,
                    "evidence_unavailable",
                ))
                continue
            if not isinstance(content, bytes) or len(content) > _MAX_EVIDENCE_BYTES:
                results.append(CriterionResult(
                    item.criterion_id, "inconclusive", item.evidence_ref, None,
                    "evidence_invalid_or_oversized",
                ))
                continue
            observed = hashlib.sha256(content).hexdigest()
            if observed == item.expected_sha256:
                results.append(CriterionResult(
                    item.criterion_id, "verified", item.evidence_ref, observed,
                    "exact_digest_match",
                ))
            else:
                results.append(CriterionResult(
                    item.criterion_id, "failed", item.evidence_ref, observed,
                    "digest_mismatch",
                ))

        statuses = {item.status for item in results}
        if "failed" in statuses:
            status = "failed"
        elif "inconclusive" in statuses:
            status = "inconclusive"
        else:
            status = "verified"
        return VerificationReport(status, tuple(results))
