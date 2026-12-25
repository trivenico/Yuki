"""Evidence-based, read-only ranking of recovery actions.

Only explicit post-action verification events contribute to effectiveness. Callback
completion without a health check is tracked as unverified, never counted as success.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Mapping


@dataclass(frozen=True)
class RecoveryInsight:
    action: str
    verified_successes: int
    verification_failures: int
    unverified_completions: int
    verified_trials: int
    success_rate: float
    confidence: str
    rank_score: float

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "verified_successes": self.verified_successes,
            "verification_failures": self.verification_failures,
            "unverified_completions": self.unverified_completions,
            "verified_trials": self.verified_trials,
            "success_rate": round(self.success_rate, 4),
            "confidence": self.confidence,
            "rank_score": round(self.rank_score, 4),
        }


class RecoveryDecisionIntelligence:
    """Summarize bounded audit events without granting execution authority."""

    MAX_EVENTS = 200
    TERMINAL_VERIFIED = "verified"
    TERMINAL_FAILED = "verification_failed"

    @classmethod
    def analyze(cls, events: Iterable[Mapping[str, object]]) -> tuple[RecoveryInsight, ...]:
        if isinstance(events, (str, bytes, Mapping)):
            raise TypeError("events must be an iterable of event mappings.")
        grouped: dict[str, dict[str, int]] = defaultdict(
            lambda: {"verified": 0, "failed": 0, "unverified": 0}
        )
        count = 0
        for event in events:
            if count >= cls.MAX_EVENTS:
                break
            count += 1
            if not isinstance(event, Mapping):
                continue
            action, status = event.get("action"), event.get("status")
            if not isinstance(action, str) or not action.strip() or len(action) > 80:
                continue
            bucket = grouped[action]
            if status == cls.TERMINAL_VERIFIED:
                bucket["verified"] += 1
            elif status == cls.TERMINAL_FAILED:
                bucket["failed"] += 1
            elif status == "completed":
                bucket["unverified"] += 1

        insights = []
        for action, counts in grouped.items():
            trials = counts["verified"] + counts["failed"]
            # Beta(1, 1) smoothing avoids treating a single success as certainty.
            score = (counts["verified"] + 1) / (trials + 2)
            confidence = "low" if trials < 5 else ("medium" if trials < 20 else "high")
            insights.append(RecoveryInsight(
                action=action,
                verified_successes=counts["verified"],
                verification_failures=counts["failed"],
                unverified_completions=counts["unverified"],
                verified_trials=trials,
                success_rate=(counts["verified"] / trials) if trials else 0.0,
                confidence=confidence,
                rank_score=score,
            ))
        insights.sort(key=lambda item: (item.rank_score, item.verified_trials, item.action), reverse=True)
        return tuple(insights)
