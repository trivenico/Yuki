"""Execution-time policy gate for recurring specialist tasks.

All resolvers are trusted host callbacks. This module stores no credentials,
approval artifacts, task payloads, or budget details.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, FrozenSet


RISK_CLASSES = frozenset({"read_only", "external_write", "high_impact"})


@dataclass(frozen=True)
class RecurringTaskPolicy:
    risk_class: str
    required_capabilities: FrozenSet[str]
    policy_version: str

    def __post_init__(self) -> None:
        if self.risk_class not in RISK_CLASSES:
            raise ValueError("invalid recurring task risk class")
        if not isinstance(self.required_capabilities, frozenset):
            raise TypeError("required_capabilities must be a frozenset")
        if any(not isinstance(item, str) or not item or len(item) > 128
               or any(ord(ch) < 32 or ord(ch) == 127 for ch in item)
               for item in self.required_capabilities):
            raise ValueError("invalid required capability")
        if not isinstance(self.policy_version, str) or not self.policy_version or len(self.policy_version) > 64:
            raise ValueError("invalid policy version")


@dataclass(frozen=True)
class RecurringExecutionDecision:
    allowed: bool
    reason_code: str
    risk_class: str
    policy_version: str


class RecurringExecutionPolicy:
    """Revalidate consent, fresh approval and workspace budget before each run."""

    def __init__(
        self,
        *,
        task_policy: Callable[[str], RecurringTaskPolicy],
        consent_check: Callable[[Any, str, str, FrozenSet[str]], bool],
        approval_check: Callable[[Any, str, str, RecurringTaskPolicy], bool],
        reserve_budget: Callable[[Any, str, str, str], bool],
    ) -> None:
        for callback in (task_policy, consent_check, approval_check, reserve_budget):
            if not callable(callback):
                raise TypeError("trusted recurring policy callbacks are required")
        self._task_policy = task_policy
        self._consent_check = consent_check
        self._approval_check = approval_check
        self._reserve_budget = reserve_budget

    def evaluate(self, *, actor: Any, workspace_id: str, occurrence: Any) -> RecurringExecutionDecision:
        task_type = getattr(occurrence, "task_type", None)
        occurrence_id = getattr(occurrence, "occurrence_id", None)
        if not isinstance(task_type, str) or not isinstance(occurrence_id, str):
            return RecurringExecutionDecision(False, "invalid_occurrence", "high_impact", "unknown")
        try:
            policy = self._task_policy(task_type)
            if not isinstance(policy, RecurringTaskPolicy):
                raise TypeError("invalid task policy")
            if self._consent_check(actor, workspace_id, task_type, policy.required_capabilities) is not True:
                return RecurringExecutionDecision(False, "consent_missing_or_revoked", policy.risk_class, policy.policy_version)
            if policy.risk_class in {"external_write", "high_impact"}:
                if self._approval_check(actor, workspace_id, occurrence_id, policy) is not True:
                    return RecurringExecutionDecision(False, "fresh_approval_required", policy.risk_class, policy.policy_version)
            if self._reserve_budget(actor, workspace_id, occurrence_id, task_type) is not True:
                return RecurringExecutionDecision(False, "workspace_budget_exhausted", policy.risk_class, policy.policy_version)
            return RecurringExecutionDecision(True, "allowed", policy.risk_class, policy.policy_version)
        except Exception:
            return RecurringExecutionDecision(False, "policy_unavailable", "high_impact", "unknown")
