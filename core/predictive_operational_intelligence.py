"""Conservative, evidence-backed trend warnings from incident observations."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class OperationalRisk:
    check_name: str
    risk: str
    current_window_failures: int
    previous_window_failures: int
    change: int
    reason: str

    def to_dict(self) -> dict:
        return {
            "check_name": self.check_name,
            "risk": self.risk,
            "current_window_failures": self.current_window_failures,
            "previous_window_failures": self.previous_window_failures,
            "change": self.change,
            "reason": self.reason,
        }


class PredictiveOperationalIntelligence:
    """Convert observed failure-frequency increases into advisory-only warnings."""

    @staticmethod
    def analyze(trends: list[Mapping[str, object]]) -> tuple[OperationalRisk, ...]:
        if not isinstance(trends, list):
            raise TypeError("trends must be a list.")
        risks = []
        for item in trends[:200]:
            if not isinstance(item, Mapping):
                continue
            name = item.get("check_name")
            current = item.get("current_window_failures")
            previous = item.get("previous_window_failures")
            if (
                not isinstance(name, str) or not name.strip() or len(name) > 80
                or isinstance(current, bool) or not isinstance(current, int) or current < 0
                or isinstance(previous, bool) or not isinstance(previous, int) or previous < 0
            ):
                continue
            change = current - previous
            if current >= 5 and change >= 3:
                level = "high"
            elif current >= 3 and change >= 1:
                level = "medium"
            elif current >= 2 and change >= 1:
                level = "low"
            else:
                continue
            risks.append(OperationalRisk(
                check_name=name,
                risk=level,
                current_window_failures=current,
                previous_window_failures=previous,
                change=change,
                reason=f"Failure observations increased by {change} between adjacent windows.",
            ))
        priority = {"high": 3, "medium": 2, "low": 1}
        risks.sort(key=lambda risk: (priority[risk.risk], risk.change, risk.current_window_failures), reverse=True)
        return tuple(risks)
