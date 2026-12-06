"""TLS-only SMTP adapter for sanitized Yuki notification events.

SMTP hosts and destination addresses are supplied by trusted host configuration.
Credentials are resolved just in time and never persisted by this adapter.
"""
from __future__ import annotations

from email.message import EmailMessage
from email.utils import formatdate
import re
import smtplib
import ssl
import uuid
from typing import Any, Callable


class EmailNotificationDeliveryError(RuntimeError):
    pass


class EmailNotificationAdapter:
    _DESTINATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    _HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
    _ADDRESS = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9.-]{1,253}$")
    _CHANNEL_LABELS = {
        "stale_cycles": "Stale OAuth refresh cycles",
        "failed_24h": "OAuth refresh failures in 24 hours",
        "due_schedules": "Due OAuth refresh schedules",
    }

    def __init__(
        self, *,
        resolve_destination: Callable[[str], Any],
        resolve_secret: Callable[[str], str],
        allowed_hosts: set[str] | frozenset[str],
        smtp_factory: Callable[..., Any] = smtplib.SMTP,
        smtp_ssl_factory: Callable[..., Any] = smtplib.SMTP_SSL,
        timeout_seconds: float = 8.0,
    ) -> None:
        if not callable(resolve_destination) or not callable(resolve_secret):
            raise TypeError("trusted destination and secret resolvers are required")
        if not isinstance(allowed_hosts, (set, frozenset)) or not allowed_hosts:
            raise ValueError("explicit SMTP host allowlist is required")
        if any(not isinstance(host, str) or not self._HOST.fullmatch(host) for host in allowed_hosts):
            raise ValueError("invalid SMTP host allowlist")
        if type(timeout_seconds) not in (int, float) or not 1 <= timeout_seconds <= 30:
            raise ValueError("timeout_seconds must be from 1 to 30")
        self._destination = resolve_destination
        self._secret = resolve_secret
        self._allowed_hosts = frozenset(allowed_hosts)
        self._smtp = smtp_factory
        self._smtp_ssl = smtp_ssl_factory
        self._timeout = float(timeout_seconds)

    @classmethod
    def _message(cls, payload: dict[str, Any]) -> tuple[str, str]:
        required = {"event_id", "alert_id", "alert_type", "transition",
                    "observed_value", "threshold", "created_at"}
        if not isinstance(payload, dict) or set(payload) != required:
            raise ValueError("invalid sanitized alert payload")
        alert_type, transition = payload["alert_type"], payload["transition"]
        if alert_type not in cls._CHANNEL_LABELS or transition not in {"opened", "resolved"}:
            raise ValueError("unsupported alert event")
        if any(type(payload[k]) is not int or payload[k] < 0
               for k in ("observed_value", "threshold", "created_at")):
            raise ValueError("invalid alert metrics")
        state = "opened" if transition == "opened" else "resolved"
        subject = f"Yuki OAuth alert {state}: {cls._CHANNEL_LABELS[alert_type]}"
        body = (
            f"Yuki OAuth refresh alert {state}.\n\n"
            f"Signal: {cls._CHANNEL_LABELS[alert_type]}\n"
            f"Observed: {payload['observed_value']}\n"
            f"Threshold: {payload['threshold']}\n"
            f"Event: {payload['event_id']}\n"
        )
        return subject, body

    def deliver(self, destination_id: str, payload: dict[str, Any], idempotency_key: str) -> bool:
        if not isinstance(destination_id, str) or not self._DESTINATION.fullmatch(destination_id):
            raise ValueError("invalid destination identifier")
        if not isinstance(idempotency_key, str) or not re.fullmatch(
            r"[0-9a-f]{32}:[A-Za-z0-9_.:-]{1,128}", idempotency_key
        ):
            raise ValueError("invalid idempotency key")
        destination = self._destination(destination_id)
        required = {"host", "port", "username", "from_address", "to_address", "secret_id"}
        if not isinstance(destination, dict) or set(destination) != required:
            raise ValueError("invalid trusted SMTP destination")
        host, port = destination["host"], destination["port"]
        username, sender, recipient, secret_id = (
            destination["username"], destination["from_address"],
            destination["to_address"], destination["secret_id"],
        )
        if not isinstance(host, str) or host not in self._allowed_hosts:
            raise ValueError("SMTP host is not allowlisted")
        if type(port) is not int or port not in {465, 587}:
            raise ValueError("SMTP must use implicit TLS or STARTTLS")
        if (not isinstance(username, str) or not username or len(username) > 254
                or not isinstance(sender, str) or not self._ADDRESS.fullmatch(sender)
                or not isinstance(recipient, str) or not self._ADDRESS.fullmatch(recipient)
                or not isinstance(secret_id, str) or not self._DESTINATION.fullmatch(secret_id)):
            raise ValueError("invalid trusted SMTP identity")
        password = self._secret(secret_id)
        if not isinstance(password, str) or not password or len(password) > 4096:
            raise EmailNotificationDeliveryError("SMTP credential unavailable")
        subject, body = self._message(payload)
        message = EmailMessage()
        message["From"] = sender
        message["To"] = recipient
        message["Subject"] = subject
        message["Date"] = formatdate(localtime=False, usegmt=True)
        domain = sender.rsplit("@", 1)[1]
        message["Message-ID"] = (
            f"<{uuid.uuid5(uuid.NAMESPACE_URL, 'yuki-email:' + idempotency_key)}@{domain}>"
        )
        message.set_content(body)
        connection = None
        try:
            context = ssl.create_default_context()
            if port == 465:
                connection = self._smtp_ssl(
                    host, port, timeout=self._timeout, context=context,
                )
            else:
                connection = self._smtp(host, port, timeout=self._timeout)
                connection.ehlo()
                connection.starttls(context=context)
                connection.ehlo()
            connection.login(username, password)
            refused = connection.send_message(message, from_addr=sender, to_addrs=[recipient])
            if refused:
                raise EmailNotificationDeliveryError("SMTP recipient rejected")
            return True
        except EmailNotificationDeliveryError:
            raise
        except Exception as exc:
            raise EmailNotificationDeliveryError("SMTP delivery failed") from exc
        finally:
            if connection is not None:
                try:
                    connection.quit()
                except Exception:
                    try:
                        connection.close()
                    except Exception:
                        pass

    def __call__(self, destination_id: str, channel: str,
                 payload: dict[str, Any], idempotency_key: str) -> bool:
        if channel != "email":
            return False
        return self.deliver(destination_id, payload, idempotency_key)
