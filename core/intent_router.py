"""Deterministic, side-effect-free intent routing for the Yuki Brain.

Routing produces a proposal only. It never reads/writes memory, builds plans,
requests tools, or executes actions; callers enforce consent and policy.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal


IntentName = Literal["chat", "remember", "retrieve", "forget", "correct", "plan", "execute", "clarify"]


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
    # Match explicit action requests in natural phrasing, not just a verb at
    # character zero. Questions about *how* to do something remain advice.
    _ACTION_VERBS = (
        "send", "delete", "publish", "purchase", "buy", "transfer", "deploy",
        "post", "share", "invite", "schedule", "cancel", "book", "submit",
        "update", "modify", "move", "rename", "upload", "install",
        "uninstall", "run", "execute",
    )
    _DIRECT_ACTION = re.compile(
        r"^(?:please\s+)?" + r"(?:" + "|".join(_ACTION_VERBS) + r")\b", re.IGNORECASE
    )
    _REQUESTED_ACTION = re.compile(
        r"\b(?:can|could|would|will)\s+you\s+(?:please\s+)?(?:"
        + "|".join(_ACTION_VERBS) + r")\b", re.IGNORECASE
    )
    _DELEGATED_ACTION = re.compile(
        r"\b(?:i want you to|go ahead and|please go ahead and)\s+(?:"
        + "|".join(_ACTION_VERBS) + r")\b", re.IGNORECASE
    )
    _HOW_TO = re.compile(r"^(?:how|what|when|where|why)\s+(?:do|can|should|would)\s+i\b", re.IGNORECASE)

    def extract_memory_candidate(self, text: str) -> str | None:
        """Extract only the content following an explicit remember/save prefix."""
        if not isinstance(text, str) or len(text) > self.MAX_INPUT_CHARS:
            raise ValueError("memory request must be bounded text.")
        normalized = text.strip()
        lowered = normalized.casefold()
        for prefix in self._REMEMBER:
            if lowered.startswith(prefix):
                return normalized[len(prefix):].lstrip(" :,-")
        return None

    def extract_memory_operation(self, text: str) -> tuple[str, str, str | None] | None:
        """Parse exact-ID memory correction/deletion commands; never infer a target."""
        if not isinstance(text, str) or len(text) > self.MAX_INPUT_CHARS:
            raise ValueError("memory operation must be bounded text.")
        normalized = text.strip()
        forget = re.fullmatch(r"(?:please\s+)?forget\s+(?:memory\s+)?([a-f0-9]{32})", normalized, re.IGNORECASE)
        if forget:
            return ("forget", forget.group(1).lower(), None)
        correct = re.fullmatch(
            r"(?:please\s+)?correct\s+memory\s+([a-f0-9]{32})\s+to\s+(.{1,4000})",
            normalized, re.IGNORECASE | re.DOTALL,
        )
        if correct:
            return ("correct", correct.group(1).lower(), correct.group(2).strip())
        return None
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
        memory_operation = self.extract_memory_operation(normalized)
        if memory_operation is not None:
            operation = memory_operation[0]
            return Intent(operation, 0.99, requires_consent=True,
                          reason="explicit_memory_" + operation + "_request")
        # Advice/instruction questions are not execution requests. Direct and
        # explicitly delegated action language is conservatively approval-gated.
        if not self._HOW_TO.search(normalized) and (
            self._DIRECT_ACTION.search(normalized)
            or self._REQUESTED_ACTION.search(normalized)
            or self._DELEGATED_ACTION.search(normalized)
        ):
            return Intent("execute", 0.92, requires_approval=True,
                          reason="explicit_external_action_request")
        if any(phrase in lowered for phrase in self._PLAN):
            return Intent("plan", 0.88, requires_approval=True, reason="planning_language")
        return Intent("chat", 0.70, reason="default_conversational_route")


__all__ = ["Intent", "IntentRouter"]
