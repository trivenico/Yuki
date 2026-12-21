"""Bounded HTTPS JSON transport for GitHub's public REST API.

Credentials are supplied by the application host and are never placed in URLs.
Redirects are rejected, TLS verification uses the platform trust store, and
response bodies are capped before JSON parsing.
"""
from __future__ import annotations

import json
import re
import ssl
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPSHandler,
    HTTPRedirectHandler,
    Request,
    build_opener,
)


_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_DEFAULT_TIMEOUT_SECONDS = 10.0
_API_PATH_RE = re.compile(
    r"^/repos/(?!\.{1,2}/)[A-Za-z0-9_.-]{1,100}/(?!\.{1,2}/)[A-Za-z0-9_.-]{1,100}/"
    r"(?:commits/(?:[0-9a-f]{40}|[0-9a-f]{64})|"
    r"git/trees/(?:[0-9a-f]{40}|[0-9a-f]{64})|"
    r"git/blobs/(?:[0-9a-f]{40}|[0-9a-f]{64}))$"
)


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubHTTPSJSONTransport:
    """Perform bounded GitHub API GETs with TLS and optional bearer auth.

    The token is an application-owned secret. Store/retrieve it using the
    platform credential vault; do not persist it in configuration or logs.
    """

    def __init__(
        self,
        *,
        token: str | None = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _MAX_RESPONSE_BYTES,
        opener: Any = None,
    ):
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not 1 <= timeout_seconds <= 60
        ):
            raise ValueError("github_transport_timeout_out_of_range")
        if (
            isinstance(max_response_bytes, bool)
            or not isinstance(max_response_bytes, int)
            or not 1024 <= max_response_bytes <= 8 * 1024 * 1024
        ):
            raise ValueError("github_transport_response_limit_out_of_range")
        if token is not None and (
            not isinstance(token, str)
            or not 1 <= len(token) <= 512
            or any(ord(char) < 33 or ord(char) > 126 for char in token)
        ):
            raise ValueError("github_transport_token_invalid")
        self._token = token
        self._timeout = float(timeout_seconds)
        self._max_response_bytes = max_response_bytes
        self._opener = opener or build_opener(
            HTTPSHandler(context=ssl.create_default_context()),
            _RejectRedirects(),
        )

    def __call__(self, url: str) -> dict[str, Any]:
        if not isinstance(url, str) or len(url) > 2048:
            raise ValueError("github_transport_url_rejected")
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError:
            raise ValueError("github_transport_url_rejected") from None
        if (
            parsed.scheme != "https"
            or parsed.hostname != "api.github.com"
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or not _API_PATH_RE.fullmatch(parsed.path)
            or (parsed.query and not (parsed.path.startswith("/repos/") and "/git/trees/" in parsed.path and parsed.query == "recursive=1"))
            or parsed.fragment
        ):
            raise ValueError("github_transport_url_rejected")

        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Yuki-Agent-Skill-Acquisition",
        }
        if self._token is not None:
            headers["Authorization"] = "Bearer " + self._token
        request = Request(url, headers=headers, method="GET")
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                raw = response.read(self._max_response_bytes + 1)
        except HTTPError:
            # Do not propagate response bodies or headers: they may contain
            # provider diagnostics and must not be copied into user-visible logs.
            raise RuntimeError("github_transport_http_error") from None
        except (URLError, TimeoutError, OSError):
            raise RuntimeError("github_transport_network_error") from None
        if len(raw) > self._max_response_bytes:
            raise ValueError("github_transport_response_too_large")
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError, RecursionError):
            raise ValueError("github_transport_json_invalid") from None
        if not isinstance(value, dict):
            raise ValueError("github_transport_json_object_required")
        return value
