"""Bounded, strict JSON request-body parsing for ASGI APIs."""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable


class RequestBodyTooLarge(ValueError):
    """Raised when an ASGI request body exceeds its configured byte limit."""


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_nonstandard_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant: {value}")


async def read_json_object(
    receive: Callable[[], Awaitable[dict[str, Any]]],
    max_bytes: int,
) -> dict[str, Any]:
    """Read one complete ASGI body and parse a bounded JSON object.

    The byte limit is enforced while streaming, before allocating an unbounded
    aggregate body. Invalid UTF-8, duplicate keys, non-finite numbers, arrays,
    scalars, malformed JSON, and disconnects fail closed.
    """
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")

    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        message_type = message.get("type")
        if message_type == "http.disconnect":
            raise ValueError("client disconnected while sending request body")
        if message_type != "http.request":
            raise ValueError("unexpected ASGI message while reading request body")

        chunk = message.get("body", b"")
        if not isinstance(chunk, bytes):
            raise ValueError("ASGI request body must be bytes")
        total += len(chunk)
        if total > max_bytes:
            raise RequestBodyTooLarge("request body exceeds configured limit")
        if chunk:
            chunks.append(chunk)
        if message.get("more_body", False) is False:
            break

    try:
        raw = b"".join(chunks).decode("utf-8", errors="strict")
        value = json.loads(
            raw,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=_reject_nonstandard_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("request body must be valid UTF-8 JSON") from exc

    if not isinstance(value, dict):
        raise ValueError("request body must be a JSON object")
    return value
