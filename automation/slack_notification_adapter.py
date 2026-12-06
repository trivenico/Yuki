"""Bounded Slack Web API adapter for sanitized Yuki notification events.

The adapter never accepts arbitrary URLs. Tokens come from a trusted host secret
resolver and are held only for the duration of one request.
"""
from __future__ import annotations

import http.client
import json
import re
import ssl
import uuid
from typing import Any, Callable


class SlackNotificationDeliveryError(RuntimeError):
    pass


class SlackNotificationAdapter:
    _DESTINATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    _CHANNEL = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,79}$")
    _TOKEN = re.compile(r"^xox[baprs]-[A-Za-z0-9-]{10,250}$")

    def __init__(
        self, *,
        resolve_destination: Callable[[str], Any],
        resolve_secret: Callable[[str], str],
        connection_factory: Callable[..., Any] = http.client.HTTPSConnection,
        timeout_seconds: float = 5.0,
        response_limit: int = 16_384,
    ) -> None:
        if not callable(resolve_destination) or not callable(resolve_secret):
            raise TypeError("trusted destination and secret resolvers are required")
        if not callable(connection_factory):
            raise TypeError("connection_factory must be callable")
        if type(timeout_seconds) not in (int, float) or not 1 <= timeout_seconds <= 30:
            raise ValueError("timeout_seconds must be from 1 to 30")
        if type(response_limit) is not int or not 1024 <= response_limit <= 65536:
            raise ValueError("response_limit must be from 1024 to 65536")
        self._destination = resolve_destination
        self._secret = resolve_secret
        self._connection_factory = connection_factory
        self._timeout = float(timeout_seconds)
        self._response_limit = response_limit

    @staticmethod
    def _message(payload: dict[str, Any]) -> str:
        if not isinstance(payload, dict) or set(payload) != {
            "event_id", "alert_id", "alert_type", "transition",
            "observed_value", "threshold", "created_at",
        }:
            raise ValueError("invalid sanitized alert payload")
        labels = {
            "stale_cycles": "Stale OAuth refresh cycles",
            "failed_24h": "OAuth refresh failures in 24 hours",
            "due_schedules": "Due OAuth refresh schedules",
        }
        if payload["alert_type"] not in labels or payload["transition"] not in {"opened", "resolved"}:
            raise ValueError("unsupported alert event")
        if any(type(payload[k]) is not int or payload[k] < 0
               for k in ("observed_value", "threshold", "created_at")):
            raise ValueError("invalid alert metrics")
        state = "opened" if payload["transition"] == "opened" else "resolved"
        return (
            f"Yuki alert {state}: {labels[payload['alert_type']]}. "
            f"Observed {payload['observed_value']}; threshold {payload['threshold']}."
        )

    def deliver(self, destination_id: str, payload: dict[str, Any], idempotency_key: str) -> bool:
        if not isinstance(destination_id, str) or not self._DESTINATION.fullmatch(destination_id):
            raise ValueError("invalid destination identifier")
        if not isinstance(idempotency_key, str) or not re.fullmatch(r"[0-9a-f]{32}:[A-Za-z0-9_.:-]{1,128}", idempotency_key):
            raise ValueError("invalid idempotency key")
        destination = self._destination(destination_id)
        if not isinstance(destination, dict) or set(destination) != {"channel_id", "secret_id"}:
            raise ValueError("invalid trusted Slack destination")
        channel = destination["channel_id"]
        secret_id = destination["secret_id"]
        if not isinstance(channel, str) or not self._CHANNEL.fullmatch(channel):
            raise ValueError("invalid Slack channel")
        if not isinstance(secret_id, str) or not self._DESTINATION.fullmatch(secret_id):
            raise ValueError("invalid Slack secret reference")
        token = self._secret(secret_id)
        if not isinstance(token, str) or not self._TOKEN.fullmatch(token):
            raise SlackNotificationDeliveryError("Slack credential unavailable")
        body = json.dumps({
            "channel": channel,
            "text": self._message(payload),
            "client_msg_id": str(uuid.uuid5(uuid.NAMESPACE_URL, "yuki-slack:" + idempotency_key)),
            "unfurl_links": False,
            "unfurl_media": False,
        }, separators=(",", ":"), allow_nan=False).encode("utf-8")
        connection = self._connection_factory(
            "slack.com", timeout=self._timeout, context=ssl.create_default_context(),
        )
        try:
            connection.request(
                "POST", "/api/chat.postMessage", body=body,
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json; charset=utf-8",
                    "Accept": "application/json",
                },
            )
            response = connection.getresponse()
            raw = response.read(self._response_limit + 1)
            if len(raw) > self._response_limit:
                raise SlackNotificationDeliveryError("Slack response exceeded limit")
            if response.status != 200:
                raise SlackNotificationDeliveryError("Slack delivery rejected")
            try:
                result = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SlackNotificationDeliveryError("Slack response invalid") from exc
            if not isinstance(result, dict) or result.get("ok") is not True:
                raise SlackNotificationDeliveryError("Slack delivery rejected")
            return True
        except SlackNotificationDeliveryError:
            raise
        except Exception as exc:
            raise SlackNotificationDeliveryError("Slack delivery failed") from exc
        finally:
            connection.close()

    def __call__(self, destination_id: str, channel: str,
                 payload: dict[str, Any], idempotency_key: str) -> bool:
        if channel != "slack":
            return False
        return self.deliver(destination_id, payload, idempotency_key)
