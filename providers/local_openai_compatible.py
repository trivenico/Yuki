"""Loopback-only OpenAI-compatible adapter for Unsloth/llama.cpp servers.

This is deliberately separate from the cloud adapter: plaintext HTTP is accepted
only for literal loopback addresses, and credentials are never sent to remote
hosts by this provider.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from providers.openai_compatible import OpenAICompatibleProvider


def _trusted_local_endpoint(base_url: str) -> str:
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("Local inference endpoint must be a loopback URL.")
    normalized = base_url.strip().rstrip("/")
    try:
        parsed = urlsplit(normalized)
        host = (parsed.hostname or "").rstrip(".").lower()
        parsed.port
    except ValueError as exc:
        raise ValueError("Local inference endpoint URL is invalid.") from exc
    if (parsed.scheme.lower() not in {"http", "https"} or not host
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("Local inference endpoint must be HTTP(S) without URL credentials.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError("Local inference endpoint must use a literal loopback IP address.") from exc
    if not address.is_loopback:
        raise ValueError("Local inference endpoint must resolve to a literal loopback IP address.")
    return normalized


class LocalOpenAICompatibleProvider(OpenAICompatibleProvider):
    """OpenAI Chat Completions adapter restricted to a local loopback server.

    Configure YUKI_LOCAL_OPENAI_API_KEY when the local server requires bearer
    authentication. The adapter inherits transcript, tool-call, streaming,
    response-size and redirect protections from the shared protocol client.
    """

    availability_scope = "local_api_key_present_only"

    def __init__(self, model, *, base_url="http://127.0.0.1:30000/v1",
                 timeout=45, environ=None):
        endpoint = _trusted_local_endpoint(base_url)
        super().__init__(
            model,
            api_key_env="YUKI_LOCAL_OPENAI_API_KEY",
            base_url="https://api.openai.com/v1",
            timeout=timeout,
            environ=environ,
        )
        # Override only after the parent has validated common model/timeout
        # invariants. The local URL has its own stricter loopback validation.
        self.base_url = endpoint

