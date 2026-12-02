"""Trusted request-scoped identity for protected tool execution.

Instances are created only by the authenticated application boundary and are
passed out-of-band from model-generated tool arguments. The bearer token is
excluded from repr and is never intended for prompts, schemas, persistence or
telemetry.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ToolExecutionContext:
    actor_id: str
    session_token: str = field(repr=False, compare=False)
    request_id: str

    def __post_init__(self) -> None:
        for value, name, maximum in (
            (self.actor_id, "actor_id", 256),
            (self.session_token, "session_token", 256),
            (self.request_id, "request_id", 160),
        ):
            if (not isinstance(value, str) or not value.strip()
                    or len(value) > maximum or "\\x00" in value):
                raise ValueError(f"{name} must be bounded non-empty text")
