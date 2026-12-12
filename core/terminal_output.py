"""Sanitize untrusted text before rendering it in an interactive terminal."""
from __future__ import annotations

import re
from typing import Any


_ESCAPE_SEQUENCE = re.compile(
    r"\\x1b(?:"
    r"\\[[0-?]*[ -/]*[@-~]"
    r"|\\][^\\x07]*(?:\\x07|\\x1b\\\\|$)"
    r"|[PX^_].*?(?:\\x1b\\\\|$)"
    r"|."
    r")"
    r"|\\x9b[0-?]*[ -/]*[@-~]"
    r"|\\x9d[^\\x07]*(?:\\x07|\\x9c|$)"
    r"|\\x90.*?(?:\\x9c|$)",
    re.DOTALL,
)
_UNSAFE_CONTROLS = re.compile(r"[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f]")


def sanitize_terminal_text(value: Any) -> str:
    """Remove terminal control sequences while retaining text, LF and tabs.

    Values are rendered as text only; this function does not interpret markup,
    normalize Unicode, or claim that the underlying content is trustworthy.
    """
    if not isinstance(value, str):
        raise TypeError("terminal output must be text")
    return _UNSAFE_CONTROLS.sub("", _ESCAPE_SEQUENCE.sub("", value))


__all__ = ["sanitize_terminal_text"]
