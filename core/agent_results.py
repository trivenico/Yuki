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
    """Return a detached JSON value or reject non-JSON, cyclic or oversized data.

    Exact built-in types only: arbitrary serialization hooks are never invoked.
    The traversal is iterative and bounds container fan-out before allocating a
    traversal stack proportional to an attacker-controlled mapping/list.
    """
    if type(max_bytes) is not int or not 1 <= max_bytes <= DEFAULT_MAX_BYTES:
        raise ValueError("max_bytes_out_of_range")
    if type(max_depth) is not int or not 0 <= max_depth <= DEFAULT_MAX_DEPTH:
        raise ValueError("max_depth_out_of_range")
    if type(max_nodes) is not int or not 1 <= max_nodes <= DEFAULT_MAX_NODES:
        raise ValueError("max_nodes_out_of_range")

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
            raise ValueError("result_node_limit_exceeded")
        if depth > max_depth:
            raise ValueError("result_depth_limit_exceeded")

        current_type = type(current)
        if current is None or current_type is bool:
            continue
        if current_type is int:
            if not -(2**63) <= current <= (2**63 - 1):
                raise ValueError("result_integer_out_of_range")
            continue
        if current_type is float:
            if not math.isfinite(current):
                raise ValueError("result_non_finite_number")
            continue
        if current_type is str:
            try:
                string_bytes += len(current.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise ValueError("result_invalid_text") from exc
            if string_bytes > max_bytes:
                raise ValueError("result_byte_limit_exceeded")
            continue
        if current_type not in (dict, list):
            raise ValueError("result_unsupported_type")
        if len(current) > max_nodes - nodes:
            raise ValueError("result_node_limit_exceeded")

        identity = id(current)
        if identity in active:
            raise ValueError("result_circular_reference")
        active.add(identity)
        stack.append((current, depth, True))

        if current_type is dict:
            children = []
            for key, child in current.items():
                if type(key) is not str:
                    raise ValueError("result_non_string_object_key")
                try:
                    string_bytes += len(key.encode("utf-8"))
                except UnicodeEncodeError as exc:
                    raise ValueError("result_invalid_object_key") from exc
                if string_bytes > max_bytes:
                    raise ValueError("result_byte_limit_exceeded")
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
        raise ValueError("result_json_encoding_failed") from exc
    if len(encoded) > max_bytes:
        raise ValueError("result_byte_limit_exceeded")
    return json.loads(encoded)
