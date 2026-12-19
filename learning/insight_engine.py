"""Deterministic, privacy-safe analysis of aggregate task outcomes.

Insights are advisory only. This module cannot create skills, modify models,
change permissions, or execute code.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any


@dataclass(frozen=True, slots=True)
class LearningInsight:
    task_type: str
    sample_count: int
    failure_count: int
    failure_rate: float
    recommendation: str


_RECOMMENDATIONS = {
    "coding": "Review coding plans, test coverage and regression checks for this task category.",
    "research": "Review source verification, freshness checks and citation coverage.",
    "writing": "Review instruction-following and user-feedback checkpoints.",
    "planning": "Review task decomposition, dependency ordering and completion criteria.",
    "file_management": "Review path validation, preview steps and destructive-action approvals.",
    "question_answering": "Review retrieval quality, uncertainty handling and answer verification.",
    "workflow": "Review workflow step reliability, tool errors and recovery behavior.",
    "other": "Review task classification and collect more structured feedback.",
}
_OUTCOMES = ("success", "partial", "failure", "user_corrected")


class LearningInsightError(ValueError):
    """Invalid aggregate evidence or analysis configuration."""


def analyze_experience_summary(
    summary: dict[str, Any], *, min_samples: int = 5,
    failure_threshold: float = 0.4,
) -> list[LearningInsight]:
    """Recommend review areas from bounded aggregates, excluding partials.

    Failure and user-corrected outcomes are negative signals. Partial outcomes
    are excluded from the failure denominator to avoid overstating failure.
    """
    if not isinstance(summary, dict) or summary.get("contains_conversation_content") is not False:
        raise LearningInsightError("summary must explicitly declare content-free aggregates")
    if type(min_samples) is not int or not 1 <= min_samples <= 10_000:
        raise LearningInsightError("min_samples must be an integer from 1 to 10000")
    if (isinstance(failure_threshold, bool)
            or not isinstance(failure_threshold, (int, float))
            or not isfinite(float(failure_threshold))
            or not 0.0 <= failure_threshold <= 1.0):
        raise LearningInsightError("failure_threshold must be finite and between 0 and 1")
    grouped = summary.get("by_task_type")
    if not isinstance(grouped, dict):
        raise LearningInsightError("by_task_type aggregates are required")
    insights = []
    for task_type, counts in grouped.items():
        if (not isinstance(task_type, str) or task_type not in _RECOMMENDATIONS
                or not isinstance(counts, dict) or set(counts) != set(_OUTCOMES)):
            raise LearningInsightError("task aggregate is malformed")
        values = {}
        for outcome in _OUTCOMES:
            value = counts[outcome]
            if type(value) is not int or value < 0:
                raise LearningInsightError("outcome counts must be non-negative integers")
            values[outcome] = value
        denominator = values["success"] + values["failure"] + values["user_corrected"]
        negative = values["failure"] + values["user_corrected"]
        if denominator < min_samples:
            continue
        rate = negative / denominator
        if rate >= float(failure_threshold):
            insights.append(LearningInsight(
                task_type, denominator, negative, round(rate, 4),
                _RECOMMENDATIONS[task_type],
            ))
    return sorted(insights, key=lambda item: (-item.failure_rate, item.task_type))
