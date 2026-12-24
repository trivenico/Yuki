"""Evidence-based, fail-closed reporting for specialist capability readiness.

Runtime evidence must come from a trusted deployment/acceptance integration.
Catalog descriptions and generated text are never proof of executable behavior.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from automation.capability_catalog import CAPABILITIES


@dataclass(frozen=True, slots=True)
class CapabilityRuntimeEvidence:
    """Independent evidence flags supplied by a trusted runtime integration."""

    handler_registered: bool = False
    permission_scoped: bool = False
    audit_enabled: bool = False
    acceptance_passed: bool = False
    side_effect_capable: bool = False

    def __post_init__(self) -> None:
        for field in (
            "handler_registered",
            "permission_scoped",
            "audit_enabled",
            "acceptance_passed",
            "side_effect_capable",
        ):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be a boolean")


@dataclass(frozen=True, slots=True)
class CapabilityReadiness:
    capability_id: str
    catalog_status: str
    readiness: str
    executable: bool
    reasons: tuple[str, ...]


_EVIDENCE_REQUIREMENTS = (
    ("handler_registered", "no_runtime_handler"),
    ("permission_scoped", "permission_scope_not_verified"),
    ("audit_enabled", "audit_not_verified"),
    ("acceptance_passed", "acceptance_suite_not_passed"),
    ("side_effect_capable", "no_real_side_effect_capability"),
)


def build_capability_readiness_report(
    evidence: Mapping[str, CapabilityRuntimeEvidence] | None = None,
) -> dict[str, object]:
    """Build a deterministic report; missing or malformed evidence fails closed.

    This function evaluates assertions supplied by a trusted caller. It does
    not independently inspect handlers, permissions, audit stores, or CI.
    """
    if evidence is None:
        evidence = {}
    if not isinstance(evidence, Mapping):
        raise TypeError("evidence_must_be_a_mapping")

    known = {item.capability_id for item in CAPABILITIES}
    for capability_id, proof in evidence.items():
        if not isinstance(capability_id, str) or capability_id not in known:
            raise ValueError("runtime_evidence_references_unknown_capability")
        if not isinstance(proof, CapabilityRuntimeEvidence):
            raise TypeError("runtime_evidence_value_invalid")

    entries: list[CapabilityReadiness] = []
    for capability in CAPABILITIES:
        proof = evidence.get(capability.capability_id, CapabilityRuntimeEvidence())
        reasons = tuple(
            reason
            for field, reason in _EVIDENCE_REQUIREMENTS
            if not getattr(proof, field)
        )
        executable = not reasons
        readiness = (
            "validated" if executable
            else "registered" if proof.handler_registered
            else "planned"
        )
        entries.append(
            CapabilityReadiness(
                capability_id=capability.capability_id,
                catalog_status=capability.status,
                readiness=readiness,
                executable=executable,
                reasons=reasons,
            )
        )

    counts = {
        state: sum(entry.readiness == state for entry in entries)
        for state in ("planned", "registered", "validated")
    }
    return {
        "total": len(entries),
        "counts": counts,
        "executable_count": counts["validated"],
        "entries": tuple(entries),
    }
