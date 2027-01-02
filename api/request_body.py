"""Shared bounded JSON request-body reader for ASGI APIs."""
from __future__ import annotations

import json


class RequestBodyTooLarge(ValueError):
    """Raised when an ASGI request body exceeds its endpoint budget."""


def _unique_object(pairs):
    """Build a JSON object while rejecting ambiguous duplicate member names."""
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate_json_key")
        value[key] = item
    return value


def _reject_non_finite_constant(value: str):
    """Reject Python's non-standard NaN/Infinity JSON extensions."""
    raise ValueError("invalid_json_constant")


async def read_json_object(receive, max_bytes: int) -> dict:
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError("max_bytes must be a non-negative integer")
    chunks = bytearray()
    while True:
        event = await receive()
        if not isinstance(event, dict):
            raise ValueError("invalid ASGI request event")
        event_type = event.get("type")
        if event_type == "http.disconnect":
            raise ValueError("client disconnected")
        if event_type != "http.request":
            raise ValueError("invalid ASGI request event")
        chunk = event.get("body", b"")
        more_body = event.get("more_body", False)
        if not isinstance(chunk, bytes):
            raise ValueError("request body chunk must be bytes")
        if type(more_body) is not bool:
            raise ValueError("request body continuation flag must be boolean")
        if len(chunks) + len(chunk) > max_bytes:
            raise RequestBodyTooLarge("request body too large")
        chunks.extend(chunk)
        if not more_body:
            break
    try:
        value = json.loads(
            chunks.decode("utf-8") or "{}",
            object_pairs_hook=_unique_object,
            parse_constant=_reject_non_finite_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ValueError("invalid JSON") from None
    if not isinstance(value, dict):
        raise ValueError("JSON body must be an object")
    return value
