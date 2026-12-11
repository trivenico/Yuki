"""Shared context budgeting for Yuki model requests.

Character limits are conservative transport guards, not tokenizer counts.
The estimator intentionally overestimates token usage for mixed Unicode text.
"""
from __future__ import annotations

from dataclasses import dataclass


# The final context assembler adds an application-owned provenance label
# and JSON string framing to each of five possible reference sources, plus
# the separators between non-empty blocks. Keep this outside provider budgets.
CONTEXT_BLOCK_FRAMING_RESERVE_CHARS = 6 * 128 + 5 * 2


@dataclass(frozen=True)
class ContextBudget:
    total_chars: int
    mandatory_chars: int
    history_chars: int
    continuity_chars: int
    owner_memory_chars: int
    working_memory_chars: int
    task_result_chars: int
    reserved_chars: int

    @property
    def optional_context_chars(self) -> int:
        return self.history_chars + self.continuity_chars + self.owner_memory_chars + self.working_memory_chars + self.task_result_chars


def estimate_token_count(text: str) -> int:
    """Conservative, dependency-free token estimate (never a provider tokenizer)."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    # Four characters/token is a common rough estimate; 3 adds safety margin
    # for code, punctuation, and non-Latin scripts without external dependencies.
    ascii_chars = sum(1 for char in text if ord(char) < 128)
    non_ascii_chars = len(text) - ascii_chars
    return (ascii_chars + 2) // 3 + non_ascii_chars


def allocate_context_budget(
    *,
    system_text: str,
    user_text: str,
    total_chars: int = 80_000,
    history_chars: int = 18_000,
    continuity_chars: int = 3_000,
    owner_memory_chars: int = 3_000,
    working_memory_chars: int = 2_000,
    task_result_chars: int = 0,
    reserve_chars: int = 8_000,
    max_system_chars: int = 10_000,
) -> ContextBudget:
    """Allocate optional context only after reserving system, user and overhead.

    Priority is recent history, then consented owner memory, explicitly
    selected task results, ephemeral working notes, and finally older-history
    continuity excerpts. Explicit task selection outranks incidental scratchpad
    context. Mandatory system guidance and the current user request are never
    truncated by this allocator.
    """
    for value, name in (
        (system_text, "system_text"),
        (user_text, "user_text"),
    ):
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a string")
    limits = (
        (total_chars, "total_chars", 1, 1_000_000),
        (history_chars, "history_chars", 0, 100_000),
        (continuity_chars, "continuity_chars", 0, 12_000),
        (owner_memory_chars, "owner_memory_chars", 0, 32_000),
        (working_memory_chars, "working_memory_chars", 0, 32_000),
        (task_result_chars, "task_result_chars", 0, 16_384),
        (reserve_chars, "reserve_chars", 0, 100_000),
        (max_system_chars, "max_system_chars", 1, 100_000),
    )
    for value, name, minimum, maximum in limits:
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be between {minimum} and {maximum}")

    mandatory = len(system_text) + len(user_text)
    if mandatory + reserve_chars > total_chars:
        raise ValueError("mandatory system/user text and reserve exceed total_chars")
    available = total_chars - mandatory - reserve_chars
    history = min(history_chars, available)
    available -= history
    system_optional = max(0, max_system_chars - len(system_text))
    owner_memory = min(owner_memory_chars, available, system_optional)
    available -= owner_memory
    system_optional -= owner_memory
    task_result = min(task_result_chars, available, system_optional)
    available -= task_result
    system_optional -= task_result
    working = min(working_memory_chars, available, system_optional)
    available -= working
    system_optional -= working
    continuity = min(continuity_chars, available, system_optional)
    return ContextBudget(
        total_chars=total_chars,
        mandatory_chars=mandatory,
        history_chars=history,
        continuity_chars=continuity,
        owner_memory_chars=owner_memory,
        working_memory_chars=working,
        task_result_chars=task_result,
        reserved_chars=total_chars - mandatory - history - continuity - owner_memory - working - task_result,
    )
