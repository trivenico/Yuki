"""Strict extraction of a single HTTP Bearer credential from an ASGI scope."""
from __future__ import annotations


def bearer_token_from_scope(scope) -> str | None:
    """Return a single bounded Bearer token; reject duplicate/malformed headers."""
    values = [
        value for key, value in scope.get("headers", ())
        if isinstance(key, bytes) and key.lower() == b"authorization"
    ]
    if len(values) != 1 or not isinstance(values[0], bytes):
        return None
    try:
        raw = values[0].decode("ascii")
    except UnicodeDecodeError:
        return None
    scheme, separator, token = raw.partition(" ")
    if (not separator or scheme.lower() != "bearer" or not token
            or token != token.strip() or any(ch.isspace() for ch in token)
            or not 20 <= len(token) <= 256):
        return None
    return token
