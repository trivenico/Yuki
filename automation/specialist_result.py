"""Versioned, validated result envelopes for text-only specialist workers.

These envelopes preserve provenance boundaries: generated text is not treated as
verified evidence, and the worker records only the material actually supplied.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SpecialistResult:
    specialist: str
    output: str
    schema_version: int = 1
    output_kind: str = "analysis_text"
    evidence_basis: str = "supplied_material_only"
    verified_externally: bool = False
    limitations: tuple[str, ...] = (
        "Generated output has not been independently verified.",
        "No external sources or tools were consulted by this worker.",
    )

    def to_payload(self) -> dict:
        validate_specialist_result(self)
        return {
            "schema_version": self.schema_version,
            "specialist": self.specialist,
            "output": self.output,
            "output_kind": self.output_kind,
            "provenance": {
                "evidence_basis": self.evidence_basis,
                "verified_externally": self.verified_externally,
            },
            "limitations": list(self.limitations),
            "execution": "text-only",
        }


def specialist_result_from_payload(payload: object) -> SpecialistResult:
    """Parse an untrusted worker payload without coercing malformed fields."""
    expected = {
        "schema_version", "specialist", "output", "output_kind",
        "provenance", "limitations", "execution",
    }
    if not isinstance(payload, dict) or set(payload) != expected:
        raise ValueError("specialist result envelope shape is invalid.")
    provenance = payload.get("provenance")
    if not isinstance(provenance, dict) or set(provenance) != {
        "evidence_basis", "verified_externally",
    }:
        raise ValueError("specialist result provenance shape is invalid.")
    limitations = payload.get("limitations")
    if not isinstance(limitations, list):
        raise ValueError("specialist result limitations must be a list.")
    if payload.get("execution") != "text-only":
        raise ValueError("unsupported specialist execution mode.")
    result = SpecialistResult(
        specialist=payload.get("specialist"),
        output=payload.get("output"),
        schema_version=payload.get("schema_version"),
        output_kind=payload.get("output_kind"),
        evidence_basis=provenance.get("evidence_basis"),
        verified_externally=provenance.get("verified_externally"),
        limitations=tuple(limitations),
    )
    validate_specialist_result(result)
    return result


def validate_specialist_result(result: SpecialistResult) -> None:
    if not isinstance(result, SpecialistResult):
        raise TypeError("result must be a SpecialistResult.")
    if type(result.schema_version) is not int or result.schema_version != 1:
        raise ValueError("unsupported specialist result schema version.")
    if not isinstance(result.specialist, str) or not result.specialist.strip() or len(result.specialist) > 80:
        raise ValueError("specialist must be bounded non-empty text.")
    if not isinstance(result.output, str) or not result.output.strip() or len(result.output) > 12_000 or "\x00" in result.output:
        raise ValueError("output must be bounded non-empty text.")
    if result.output_kind != "analysis_text":
        raise ValueError("unsupported specialist output kind.")
    if result.evidence_basis != "supplied_material_only":
        raise ValueError("unsupported evidence basis.")
    if type(result.verified_externally) is not bool or result.verified_externally:
        raise ValueError("text-only worker cannot assert external verification.")
    if not isinstance(result.limitations, tuple) or not 1 <= len(result.limitations) <= 8:
        raise ValueError("limitations must be a bounded tuple.")
    if any(not isinstance(item, str) or not item.strip() or len(item) > 300 for item in result.limitations):
        raise ValueError("each limitation must be bounded non-empty text.")
