"""Evidence-based readiness reporting for Yuki's specialist capability catalog."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Mapping
from automation.capability_catalog import CAPABILITIES

@dataclass(frozen=True, slots=True)
class CapabilityRuntimeEvidence:
    handler_registered: bool = False
    permission_scoped: bool = False
    audit_enabled: bool = False
    acceptance_passed: bool = False
    side_effect_capable: bool = False

    def __post_init__(self) -> None:
        for field in ("handler_registered", "permission_scoped", "audit_enabled", "acceptance_passed", "side_effect_capable"):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be a boolean")

@dataclass(frozen=True, slots=True)
class CapabilityReadiness:
    capability_id: str
    catalog_status: str
    readiness: str
    executable: bool
    reasons: tuple[str, ...]

def build_capability_readiness_report(evidence: Mapping[str, CapabilityRuntimeEvidence] | None = None) -> dict[str, object]:
    """Fail-closed report; registration or text generation alone is not execution."""
    if evidence is None:
        evidence = {}
    if not isinstance(evidence, Mapping):
        raise TypeError("evidence must be a mapping")
    known = {item.capability_id for item in CAPABILITIES}
    if any(key not in known for key in evidence):
        raise ValueError("runtime evidence references an unknown capability")
    if any(not isinstance(value, CapabilityRuntimeEvidence) for value in evidence.values()):
        raise TypeError("each evidence value must be CapabilityRuntimeEvidence")
    entries = []
    for item in CAPABILITIES:
        proof = evidence.get(item.capability_id, CapabilityRuntimeEvidence())
        reasons = []
        for field, reason in (
            ("handler_registered", "no_runtime_handler"),
            ("permission_scoped", "permission_scope_not_verified"),
            ("audit_enabled", "audit_not_verified"),
            ("acceptance_passed", "acceptance_suite_not_passed"),
            ("side_effect_capable", "no_real_side_effect_capability"),
        ):
            if not getattr(proof, field):
                reasons.append(reason)
        validated = not reasons
        readiness = "validated" if validated else ("registered" if proof.handler_registered else "planned")
        entries.append(CapabilityReadiness(item.capability_id, item.status, readiness, validated, tuple(reasons)))
    counts = {key: sum(entry.readiness == key for entry in entries) for key in ("planned", "registered", "validated")}
    return {"total": len(entries), "counts": counts, "executable_count": counts["validated"], "entries": tuple(entries)}
