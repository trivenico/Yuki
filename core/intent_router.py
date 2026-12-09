"""Deterministic, side-effect-free intent routing for the Yuki Brain.

Routing produces a proposal only. It never reads/writes memory, builds plans,
requests tools, or executes actions; callers enforce consent and policy.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


IntentName = Literal["chat", "remember", "retrieve", "plan", "execute", "clarify"]


@dataclass(frozen=True)
class Intent:
    name: IntentName
    confidence: float
    requires_consent: bool = False
    requires_approval: bool = False
    reason: str = ""


class IntentRouter:
    """Route obvious requests conservatively; ambiguous requests remain chat/clarify."""

    MAX_INPUT_CHARS = 20_000

    _REMEMBER = ("remember that", "save this", "remember this", "store this")
    _RETRIEVE = ("what do you remember", "what did i tell you", "recall ", "find in my memories")
    _PLAN = ("plan ", "help me plan", "break down", "make a plan", "research and build")
    _EXECUTE = ("send ", "delete ", "publish ", "purchase ", "transfer ", "deploy ")

    def route(self, text: str) -> Intent:
        if not isinstance(text, str):
            raise TypeError("intent input must be text.")
        normalized = text.strip()
        if not normalized:
            return Intent("clarify", 1.0, reason="empty_input")
        if len(normalized) > self.MAX_INPUT_CHARS:
            raise ValueError("intent input exceeds the supported size limit.")
        lowered = normalized.casefold()

        if any(lowered.startswith(prefix) for prefix in self._REMEMBER):
            return Intent("remember", 0.98, requires_consent=True, reason="explicit_memory_request")
        if any(phrase in lowered for phrase in self._RETRIEVE):
            return Intent("retrieve", 0.96, requires_consent=True, reason="memory_recall_request")
        if any(lowered.startswith(prefix) for prefix in self._EXECUTE):
            return Intent("execute", 0.90, requires_approval=True, reason="external_side_effect_request")
        if any(phrase in lowered for phrase in self._PLAN):
            return Intent("plan", 0.88, requires_approval=True, reason="planning_language")
        return Intent("chat", 0.70, reason="default_conversational_route")


__all__ = ["Intent", "IntentRouter"]
