"""Conservative temporal labels for saved-memory context.

This module classifies explicit language and retention metadata only. It does
not infer that a fact is true now, resolve conflicts, or mutate stored memory.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

_HISTORICAL = re.compile(
    r"\\b(?:used to|formerly|previously|no longer|in the past|back then|was my|were my|used by me)\\b",
    re.IGNORECASE,
)
_FUTURE_INTENT = re.compile(
    r"\\b(?:i plan to|i intend to|i am going to|my goal is to|i hope to|i want to)\\b",
    re.IGNORECASE,
)

def classify_temporal_status(text: str, *, expires_at: str | None = None, now: datetime | None = None) -> dict[str, str | None]:
    """Return an advisory temporal label without rewriting source text."""
    if not isinstance(text, str) or not text.strip() or len(text) > 32_000:
        raise ValueError("text must be non-empty bounded text")
    current = now or datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime")
    current = current.astimezone(timezone.utc)
    if expires_at is not None:
        if not isinstance(expires_at, str) or not expires_at.strip() or len(expires_at) > 64:
            raise ValueError("expires_at must be a bounded timezone-aware timestamp")
        try:
            expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("expires_at must be a valid ISO-8601 timestamp") from exc
        if expiry.tzinfo is None or expiry.utcoffset() is None:
            raise ValueError("expires_at must include a timezone")
        if expiry.astimezone(timezone.utc) <= current:
            return {"status": "expired", "reason": "retention_expired"}
    if _HISTORICAL.search(text):
        return {"status": "historical", "reason": "explicit_historical_language"}
    if _FUTURE_INTENT.search(text):
        return {"status": "future_intent", "reason": "explicit_owner_intent_language"}
    return {"status": "current_or_unspecified", "reason": None}

__all__ = ["classify_temporal_status"]
