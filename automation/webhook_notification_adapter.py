"""HTTPS webhook adapter with host allowlisting and DNS-pinned public IPs.

Webhook URLs and secret references are resolved only from trusted host-owned
configuration. Tenant/model payloads cannot select a URL, host, port, or secret.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import socket
import ssl
from typing import Any, Callable
from urllib.parse import urlsplit


class WebhookNotificationDeliveryError(RuntimeError):
    pass


class WebhookNotificationAdapter:
    _DESTINATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    _SECRET = _DESTINATION
    _HOST = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    _IDEMPOTENCY = re.compile(r"^[0-9a-f]{32}:[A-Za-z0-9_.:-]{1,128}$")

    def __init__(
        self, *, resolve_destination: Callable[[str], Any],
        resolve_secret: Callable[[str], str],
        allowed_hosts: set[str] | frozenset[str],
        resolve_addresses: Callable[[str, int], Any] | None = None,
        connect: Callable[..., Any] = socket.create_connection,
        tls_context: ssl.SSLContext | None = None,
        timeout_seconds: float = 5.0,
        response_limit: int = 8192,
    ) -> None:
        if not callable(resolve_destination) or not callable(resolve_secret):
            raise TypeError("trusted destination and secret resolvers are required")
        if not isinstance(allowed_hosts, (set, frozenset)) or not allowed_hosts:
            raise ValueError("explicit webhook host allowlist is required")
        normalized = set()
        for host in allowed_hosts:
            if not isinstance(host, str) or not host or host != host.lower() or host.endswith("."):
                raise ValueError("invalid webhook host allowlist")
            if not self._HOST.fullmatch(host):
                raise ValueError("invalid webhook host allowlist")
            normalized.add(host)
        if type(timeout_seconds) not in (int, float) or not 1 <= timeout_seconds <= 30:
            raise ValueError("timeout_seconds must be from 1 to 30")
        if type(response_limit) is not int or not 512 <= response_limit <= 65536:
            raise ValueError("response_limit must be from 512 to 65536")
        if not callable(connect) or (resolve_addresses is not None and not callable(resolve_addresses)):
            raise TypeError("trusted network functions must be callable")
        self._destination = resolve_destination
        self._secret = resolve_secret
        self._allowed_hosts = frozenset(normalized)
        self._resolve = resolve_addresses or self._system_resolve
        self._connect = connect
        self._tls = tls_context or ssl.create_default_context()
        self._timeout = float(timeout_seconds)
        self._response_limit = response_limit

    @staticmethod
    def _system_resolve(host: str, port: int) -> list[str]:
        return list(dict.fromkeys(
            item[4][0] for item in socket.getaddrinfo(
                host, port, type=socket.SOCK_STREAM,
            )
        ))

    @staticmethod
    def _message(payload: dict[str, Any]) -> bytes:
        required = {
            "event_id", "alert_id", "alert_type", "transition",
            "observed_value", "threshold", "created_at",
        }
        if not isinstance(payload, dict) or set(payload) != required:
            raise ValueError("invalid sanitized alert payload")
        if payload["alert_type"] not in {"stale_cycles", "failed_24h", "due_schedules"}:
            raise ValueError("unsupported alert type")
        if payload["transition"] not in {"opened", "resolved"}:
            raise ValueError("unsupported alert transition")
        for key in ("event_id", "alert_id"):
            if not isinstance(payload[key], str) or not re.fullmatch(r"[0-9a-f]{32}", payload[key]):
                raise ValueError("invalid alert identity")
        if any(type(payload[key]) is not int or payload[key] < 0
               for key in ("observed_value", "threshold", "created_at")):
            raise ValueError("invalid alert metrics")
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")

    def _validated_target(self, destination_id: str) -> tuple[str, str, str]:
        if not isinstance(destination_id, str) or not self._DESTINATION.fullmatch(destination_id):
            raise ValueError("invalid destination identifier")
        destination = self._destination(destination_id)
        if not isinstance(destination, dict) or set(destination) != {"url", "secret_id"}:
            raise ValueError("invalid trusted webhook destination")
        url, secret_id = destination["url"], destination["secret_id"]
        if not isinstance(url, str) or len(url) > 4096:
            raise ValueError("invalid trusted webhook URL")
        if not isinstance(secret_id, str) or not self._SECRET.fullmatch(secret_id):
            raise ValueError("invalid webhook secret reference")
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or parsed.port not in (None, 443)):
            raise ValueError("webhook URL must be HTTPS on port 443 without credentials or query")
        host = parsed.hostname.lower()
        if host not in self._allowed_hosts:
            raise ValueError("webhook host is not allowlisted")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError("webhook host must be an allowlisted DNS name")
        path = parsed.path or "/"
        if (not path.startswith("/") or len(path) > 2048
                or any(ord(c) < 0x20 or ord(c) == 0x7f for c in path)
                or "\r" in path or "\n" in path):
            raise ValueError("invalid webhook request path")
        return host, path, secret_id

    def deliver(self, destination_id: str, payload: dict[str, Any], idempotency_key: str) -> bool:
        if not isinstance(idempotency_key, str) or not self._IDEMPOTENCY.fullmatch(idempotency_key):
            raise ValueError("invalid idempotency key")
        host, path, secret_id = self._validated_target(destination_id)
        body = self._message(payload)
        # Resolve once, reject the entire answer if any record is non-public, and
        # connect directly to a validated address to prevent DNS rebinding.
        addresses = self._resolve(host, 443)
        if not isinstance(addresses, (list, tuple)) or not addresses or len(addresses) > 16:
            raise WebhookNotificationDeliveryError("webhook DNS resolution failed")
        safe_addresses = []
        for raw in addresses:
            try:
                address = ipaddress.ip_address(raw)
            except (ValueError, TypeError) as exc:
                raise WebhookNotificationDeliveryError("webhook DNS resolution invalid") from exc
            if not address.is_global or address.is_multicast or address.is_reserved or address.is_unspecified:
                raise WebhookNotificationDeliveryError("webhook resolved to a non-public address")
            safe_addresses.append(str(address))
        secret = self._secret(secret_id)
        if not isinstance(secret, str) or not secret or len(secret) > 4096:
            raise WebhookNotificationDeliveryError("webhook credential unavailable")
        signature = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        last_error = None
        for address in safe_addresses:
            raw_socket = None
            secure_socket = None
            try:
                raw_socket = self._connect((address, 443), timeout=self._timeout)
                raw_socket.settimeout(self._timeout)
                secure_socket = self._tls.wrap_socket(raw_socket, server_hostname=host)
                request = (
                    f"POST {path} HTTP/1.1\r\n"
                    f"Host: {host}\r\n"
                    "Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"Idempotency-Key: {idempotency_key}\r\n"
                    f"X-Yuki-Signature: sha256={signature}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + body
                secure_socket.sendall(request)
                response = http.client.HTTPResponse(secure_socket)
                response.begin()
                response_body = response.read(self._response_limit + 1)
                if len(response_body) > self._response_limit:
                    raise WebhookNotificationDeliveryError("webhook response exceeded limit")
                # Redirects are deliberately not followed; any non-2xx is a failure.
                if not 200 <= response.status < 300:
                    raise WebhookNotificationDeliveryError("webhook delivery rejected")
                return True
            except WebhookNotificationDeliveryError:
                raise
            except Exception as exc:
                last_error = exc
            finally:
                if secure_socket is not None:
                    secure_socket.close()
                elif raw_socket is not None:
                    raw_socket.close()
        raise WebhookNotificationDeliveryError("webhook delivery failed") from last_error

    def __call__(self, destination_id: str, channel: str,
                 payload: dict[str, Any], idempotency_key: str) -> bool:
        if channel != "webhook":
            return False
        return self.deliver(destination_id, payload, idempotency_key)
