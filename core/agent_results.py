"""Strict, bounded JSON result validation for trusted specialist handlers."""
from __future__ import annotations

import json
import math
from typing import Any


DEFAULT_MAX_BYTES = 64 * 1024
DEFAULT_MAX_DEPTH = 8
DEFAULT_MAX_NODES = 1_000


def validate_agent_result(
    value: Any,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_nodes: int = DEFAULT_MAX_NODES,
) -> Any:
    """Return a detached JSON value or raise ValueError when it exceeds policy.

    Only exact built-in JSON types are accepted. This avoids invoking custom
    serialization hooks on arbitrary handler-returned objects.
    """
    if type(max_bytes) is not int or not 1 <= max_bytes <= DEFAULT_MAX_BYTES:
        raise ValueError("max_bytes must be between 1 and the configured maximum.")
    if type(max_depth) is not int or not 0 <= max_depth <= DEFAULT_MAX_DEPTH:
        raise ValueError("max_depth exceeds the configured maximum.")
    if type(max_nodes) is not int or not 1 <= max_nodes <= DEFAULT_MAX_NODES:
        raise ValueError("max_nodes exceeds the configured maximum.")

    nodes = 0
    string_bytes = 0
    active: set[int] = set()
    stack: list[tuple[Any, int, bool]] = [(value, 0, False)]

    while stack:
        current, depth, exiting = stack.pop()
        if exiting:
            active.remove(id(current))
            continue

        nodes += 1
        if nodes > max_nodes:
            raise ValueError("Agent result contains too many values.")
        if depth > max_depth:
            raise ValueError("Agent result is nested too deeply.")

        current_type = type(current)
        if current is None or current_type is bool:
            continue
        if current_type is int:
            if not -(2**63) <= current <= (2**63 - 1):
                raise ValueError("Agent result integer is outside the supported range.")
            continue
        if current_type is float:
            if not math.isfinite(current):
                raise ValueError("Agent result contains a non-finite number.")
            continue
        if current_type is str:
            if len(current) > max_bytes:
                raise ValueError("Agent result exceeds the size limit.")
            try:
                string_bytes += len(current.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise ValueError("Agent result contains invalid text.") from exc
            if string_bytes > max_bytes:
                raise ValueError("Agent result exceeds the size limit.")
            continue
        if current_type not in (dict, list):
            raise ValueError("Agent result contains an unsupported value type.")

        if len(current) > max_nodes - nodes:
            raise ValueError("Agent result contains too many values.")
        identity = id(current)
        if identity in active:
            raise ValueError("Agent result contains a circular reference.")
        active.add(identity)
        stack.append((current, depth, True))

        if current_type is dict:
            children = []
            for key, child in current.items():
                if type(key) is not str:
                    raise ValueError("Agent result object keys must be strings.")
                if len(key) > max_bytes:
                    raise ValueError("Agent result exceeds the size limit.")
                try:
                    string_bytes += len(key.encode("utf-8"))
                except UnicodeEncodeError as exc:
                    raise ValueError("Agent result contains an invalid object key.") from exc
                if string_bytes > max_bytes:
                    raise ValueError("Agent result exceeds the size limit.")
                children.append(child)
        else:
            children = current

        for child in reversed(children):
            stack.append((child, depth + 1, False))

    try:
        encoded = json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise ValueError("Agent result could not be encoded safely.") from exc
    if len(encoded) > max_bytes:
        raise ValueError("Agent result exceeds the size limit.")
    return json.loads(encoded)
