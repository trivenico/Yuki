"""Evidence-based root-cause candidates from explicitly declared dependencies."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from core.resilience import HealthReport


@dataclass(frozen=True)
class RootCauseCandidate:
    dependency: str
    affected_checks: tuple[str, ...]
    dependency_check_status: str
    confidence: str
    explanation: str

    def to_dict(self) -> dict:
        return {
            "dependency": self.dependency,
            "affected_checks": list(self.affected_checks),
            "dependency_check_status": self.dependency_check_status,
            "confidence": self.confidence,
            "explanation": self.explanation,
        }


class RootCauseIntelligence:
    """Find shared declared dependencies among simultaneously failing checks.

    This is correlation, not proof of causation. The graph is supplied by trusted
    application configuration; no dependency is inferred from check names.
    """

    @staticmethod
    def analyze(
        report: HealthReport,
        dependency_graph: Mapping[str, tuple[str, ...] | list[str]],
    ) -> tuple[RootCauseCandidate, ...]:
        if not isinstance(report, HealthReport):
            raise TypeError("report must be a HealthReport.")
        if not isinstance(dependency_graph, Mapping):
            raise TypeError("dependency_graph must be a mapping.")
        states = {check.name: check.status for check in report.checks}
        failed = {name for name, status in states.items() if status in {"unhealthy", "error"}}
        candidates = []
        for dependency, dependents in dependency_graph.items():
            if (
                not isinstance(dependency, str) or not dependency.strip() or len(dependency) > 80
                or not isinstance(dependents, (tuple, list)) or len(dependents) > 100
            ):
                continue
            valid = {
                name for name in dependents
                if isinstance(name, str) and name in failed and name != dependency
            }
            if len(valid) < 2:
                continue
            direct_status = states.get(dependency, "not_monitored")
            if direct_status in {"unhealthy", "error"}:
                confidence = "high"
                explanation = "The dependency health check and multiple dependent checks are failing."
            elif direct_status == "healthy":
                confidence = "low"
                explanation = "Multiple dependent checks are failing while the monitored dependency reports healthy."
            else:
                confidence = "medium"
                explanation = "Multiple failing checks share this declared dependency; its own health is not monitored."
            candidates.append(RootCauseCandidate(
                dependency=dependency,
                affected_checks=tuple(sorted(valid)),
                dependency_check_status=direct_status,
                confidence=confidence,
                explanation=explanation,
            ))
        rank = {"high": 3, "medium": 2, "low": 1}
        candidates.sort(key=lambda item: (rank[item.confidence], len(item.affected_checks), item.dependency), reverse=True)
        return tuple(candidates)
