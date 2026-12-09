"""Bounded conversation-history selection for Yuki's attention budget.

Mandatory system policy is assembled separately and is never evicted to fit
history. This module selects a contiguous recent suffix without truncating
message content or changing its meaning.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


DEFAULT_HISTORY_MAX_CHARS = 24_000
DEFAULT_HISTORY_MAX_MESSAGES = 126


def assemble_recent_history(
    history: Sequence[Mapping[str, Any]],
    *,
    max_chars: int = DEFAULT_HISTORY_MAX_CHARS,
    max_messages: int = DEFAULT_HISTORY_MAX_MESSAGES,
) -> list[dict[str, str]]:
    """Return the newest contiguous history suffix within strict bounds."""
    if not isinstance(history, (list, tuple)):
        raise TypeError("history must be a list or tuple.")
    if type(max_chars) is not int or not 256 <= max_chars <= 100_000:
        raise ValueError("max_chars must be between 256 and 100000.")
    if type(max_messages) is not int or not 1 <= max_messages <= 126:
        raise ValueError("max_messages must be between 1 and 126.")
    normalized: list[dict[str, str]] = []
    for item in history:
        if not isinstance(item, Mapping):
            raise ValueError("history entries must be mappings.")
        role, content = item.get("role"), item.get("content")
        if not isinstance(role, str) or role not in {"user", "assistant"} or not isinstance(content, str):
            raise ValueError("history entries require user/assistant roles and text content.")
        normalized.append({"role": role, "content": content})

    selected: list[dict[str, str]] = []
    used_chars = 0
    for item in reversed(normalized[-max_messages:]):
        cost = len(item["role"]) + len(item["content"])
        if cost > max_chars - used_chars:
            break
        selected.append(item)
        used_chars += cost
    selected.reverse()
    return selected
