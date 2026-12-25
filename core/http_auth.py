"""Strict parsing for ASGI bearer authentication headers.

ASGI preserves repeated header fields. Authentication must reject ambiguity
rather than selecting a credential based on proxy or server header ordering.
"""
from __future__ import annotations


def bearer_token_from_scope(scope: object, *, min_length: int = 1, max_length: int = 256) -> str | None:
    """Return one syntactically valid bearer token, or None."""
    if type(min_length) is not int or type(max_length) is not int or min_length < 1 or max_length < min_length:
        raise ValueError("invalid_bearer_token_length_bounds")
    if not isinstance(scope, dict):
        return None
    headers = scope.get("headers", ())
    if not isinstance(headers, (tuple, list)):
        return None
    values = []
    for header in headers:
        if not isinstance(header, (tuple, list)) or len(header) != 2:
            continue
        key, value = header
        if isinstance(key, bytes) and key.lower() == b"authorization":
            values.append(value)
    if len(values) != 1 or not isinstance(values[0], bytes):
        return None
    raw = values[0].decode("latin-1")
    scheme, separator, token = raw.partition(" ")
    if (not separator or scheme.lower() != "bearer" or not min_length <= len(token) <= max_length
            or token != token.strip() or any(character.isspace() for character in token)):
        return None
    return token
