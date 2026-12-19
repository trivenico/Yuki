"""Human-gated lifecycle for evolving skills, models and Yuki code.

This immutable state machine records evidence and enforces promotion gates. It
never executes generated code, installs skills, changes model weights or deploys.
It is an in-memory contract, not a durable scheduler or artifact store.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Literal

_KIND = frozenset({"skill", "model", "code", "workflow"})
_STATUS = frozenset({
    "proposed", "validated", "approved", "staged", "active",
    "rejected", "rolled_back",
})
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class EvolutionGateError(ValueError):
    """An evolution candidate failed a lifecycle gate."""


@dataclass(frozen=True, slots=True)
class EvolutionCandidate:
    candidate_id: str
    kind: str
    artifact_digest: str
    status: str = "proposed"
    test_digest: str | None = None
    evaluation_digest: str | None = None
    approved_by: str | None = None
    staged_ref: str | None = None
    rollback_ref: str | None = None
    rejection_reason: str | None = None
    activated_by: str | None = None
    rolled_back_by: str | None = None


def _digest(value: object, field: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise EvolutionGateError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _candidate(candidate: EvolutionCandidate) -> None:
    if not isinstance(candidate, EvolutionCandidate):
        raise EvolutionGateError("candidate must be an EvolutionCandidate")
    if not isinstance(candidate.candidate_id, str) or not _ID.fullmatch(candidate.candidate_id):
        raise EvolutionGateError("candidate identity is invalid")
    if not isinstance(candidate.kind, str) or candidate.kind not in _KIND:
        raise EvolutionGateError("candidate kind is invalid")
    _digest(candidate.artifact_digest, "artifact_digest")
    if candidate.status not in _STATUS:
        raise EvolutionGateError("candidate status is invalid")


def propose(*, candidate_id: str, kind: str, artifact_digest: str) -> EvolutionCandidate:
    if not isinstance(candidate_id, str) or not _ID.fullmatch(candidate_id):
        raise EvolutionGateError("candidate_id is invalid")
    if not isinstance(kind, str) or kind not in _KIND:
        raise EvolutionGateError("unsupported evolution candidate kind")
    return EvolutionCandidate(
        candidate_id=candidate_id, kind=kind,
        artifact_digest=_digest(artifact_digest, "artifact_digest"),
    )


def record_validation(
    candidate: EvolutionCandidate, *, tests_passed: bool, test_digest: str,
    evaluation_passed: bool, evaluation_digest: str,
) -> EvolutionCandidate:
    _require(candidate, "proposed")
    if tests_passed is not True or evaluation_passed is not True:
        raise EvolutionGateError("candidate must pass tests and evaluation")
    return replace(
        candidate, status="validated",
        test_digest=_digest(test_digest, "test_digest"),
        evaluation_digest=_digest(evaluation_digest, "evaluation_digest"),
    )


def approve(candidate: EvolutionCandidate, *, actor_id: str) -> EvolutionCandidate:
    _require(candidate, "validated")
    if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
        raise EvolutionGateError("a human approver identity is required")
    return replace(candidate, status="approved", approved_by=actor_id.strip())


def stage(
    candidate: EvolutionCandidate, *, staged_ref: str, rollback_ref: str,
) -> EvolutionCandidate:
    _require(candidate, "approved")
    for value, field in ((staged_ref, "staged_ref"), (rollback_ref, "rollback_ref")):
        if not isinstance(value, str) or not value.strip() or len(value) > 512:
            raise EvolutionGateError(f"{field} must be a bounded immutable reference")
    if staged_ref == rollback_ref:
        raise EvolutionGateError("staged and rollback references must differ")
    return replace(candidate, status="staged", staged_ref=staged_ref, rollback_ref=rollback_ref)


def activate(candidate: EvolutionCandidate, *, operator_id: str) -> EvolutionCandidate:
    _require(candidate, "staged")
    if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 200:
        raise EvolutionGateError("explicit activation operator identity is required")
    if not candidate.approved_by:
        raise EvolutionGateError("human approval evidence is missing")
    if not candidate.rollback_ref:
        raise EvolutionGateError("rollback reference is required before activation")
    return replace(candidate, status="active", activated_by=operator_id.strip())


def rollback(candidate: EvolutionCandidate, *, operator_id: str) -> EvolutionCandidate:
    _require(candidate, "active")
    if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 200:
        raise EvolutionGateError("explicit rollback operator identity is required")
    return replace(candidate, status="rolled_back", rolled_back_by=operator_id.strip())


def reject(candidate: EvolutionCandidate, *, reason: str) -> EvolutionCandidate:
    _candidate(candidate)
    if candidate.status in {"active", "rolled_back", "rejected"}:
        raise EvolutionGateError("candidate cannot be rejected in its current state")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise EvolutionGateError("a bounded rejection reason is required")
    return replace(candidate, status="rejected", rejection_reason=reason.strip())


def _require(candidate: EvolutionCandidate, expected: Literal[
    "proposed", "validated", "approved", "staged", "active",
]) -> None:
    _candidate(candidate)
    if candidate.status != expected:
        raise EvolutionGateError(f"candidate must be in {expected!r} state")
    if expected in {"validated", "approved", "staged", "active"}:
        _digest(candidate.test_digest, "test_digest")
        _digest(candidate.evaluation_digest, "evaluation_digest")
    if expected in {"approved", "staged", "active"}:
        if not isinstance(candidate.approved_by, str) or not candidate.approved_by.strip():
            raise EvolutionGateError("human approval evidence is missing")
    if expected in {"staged", "active"}:
        if not isinstance(candidate.staged_ref, str) or not candidate.staged_ref.strip():
            raise EvolutionGateError("staging evidence is missing")
        if not isinstance(candidate.rollback_ref, str) or not candidate.rollback_ref.strip():
            raise EvolutionGateError("rollback evidence is missing")
