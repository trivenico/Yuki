"""Deterministic, privacy-safe analysis of aggregate task outcomes.

Insights are recommendations only. This module cannot create skills, modify
models, change permissions, or execute code.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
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


class LearningInsightError(ValueError):
    """Invalid aggregate evidence or analysis configuration."""


def analyze_experience_summary(
    summary: dict[str, Any], *, min_samples: int = 5,
    failure_threshold: float = 0.4,
) -> list[LearningInsight]:
    """Return deterministic improvement suggestions from aggregate counts."""
    if not isinstance(summary, dict) or summary.get("contains_conversation_content") is not False:
        raise LearningInsightError("summary must explicitly declare content-free aggregates")
    if type(min_samples) is not int or not 1 <= min_samples <= 10_000:
        raise LearningInsightError("min_samples must be an integer from 1 to 10000")
    if (isinstance(failure_threshold, bool) or not isinstance(failure_threshold, (int, float))
            or not 0.0 <= failure_threshold <= 1.0
            or not math.isfinite(failure_threshold)):
        raise LearningInsightError("failure_threshold must be between 0 and 1")
    grouped = summary.get("by_task_type")
    by_outcome = summary.get("by_outcome")
    total = summary.get("total")
    training_eligible = summary.get("training_eligible_signals")
    outcomes = ("success", "partial", "failure", "user_corrected")
    if not isinstance(grouped, dict) or not isinstance(by_outcome, dict):
        raise LearningInsightError("task and outcome aggregates are required")
    if type(total) is not int or not 0 <= total <= 10_000:
        raise LearningInsightError("total must be a non-negative integer")
    if type(training_eligible) is not int or not 0 <= training_eligible <= total:
        raise LearningInsightError("training eligibility count is invalid")
    if set(by_outcome) != set(outcomes) or any(
        type(by_outcome[name]) is not int or not 0 <= by_outcome[name] <= 10_000
        for name in outcomes
    ):
        raise LearningInsightError("outcome aggregate is malformed")
    observed_by_outcome = {name: 0 for name in outcomes}
    insights = []
    for task_type, counts in grouped.items():
        if (not isinstance(task_type, str) or task_type not in _RECOMMENDATIONS
                or not isinstance(counts, dict)):
            raise LearningInsightError("task aggregate is malformed")
        if set(counts) != set(outcomes):
            raise LearningInsightError("task outcome aggregate is incomplete or contains unknown fields")
        values = {}
        for outcome in outcomes:
            value = counts[outcome]
            if type(value) is not int or not 0 <= value <= 10_000:
                raise LearningInsightError("outcome counts must be non-negative integers")
            values[outcome] = value
            observed_by_outcome[outcome] += value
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
    if observed_by_outcome != by_outcome or sum(observed_by_outcome.values()) != total:
        raise LearningInsightError("aggregate totals are inconsistent")
    return sorted(insights, key=lambda item: (-item.failure_rate, item.task_type))
