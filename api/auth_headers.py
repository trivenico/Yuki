"""Strict parsing helpers for security-sensitive ASGI headers."""


def single_authorization_header(scope):
    """Return the sole byte-valued Authorization header, otherwise fail closed."""
    values = [
        value
        for key, value in scope.get("headers", [])
        if isinstance(key, bytes)
        and key.lower() == b"authorization"
        and isinstance(value, bytes)
    ]
    return values[0] if len(values) == 1 else None
