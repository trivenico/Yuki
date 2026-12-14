"""Authenticated HTTPS client for Yuki's cloud device and inference APIs.

Credentials are supplied by the caller and retained only in memory. This module
never writes tokens to disk, follows redirects, retries credential-bearing
requests, or permits clear-text HTTP endpoints.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
import re
import ssl
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

_MAX_REQUEST_BYTES = 70_000
_MAX_RESPONSE_BYTES = 300_000
_DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")


class RemoteYukiError(RuntimeError):
    """A bounded, non-secret-bearing remote API failure."""

    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(f"Yuki remote request failed ({status}: {code}).")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("invalid_json_constant")


def _decode_object(raw: bytes) -> dict[str, Any]:
    value = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_strict_object,
        parse_constant=_reject_constant,
    )
    if not isinstance(value, dict):
        raise ValueError("response_not_object")
    return value




class RemoteDeviceCredentialStore:
    """Store paired-device bearer tokens only in an injected OS credential vault.

    The store deliberately has no file fallback. Callers should pass the
    recognized platform keyring returned by ui.desktop.auth.load_os_keyring.
    """

    def __init__(self, keyring_backend: Any, *, service_name: str = "yuki.desktop.remote-device"):
        required = ("get_password", "set_password", "delete_password")
        if any(not callable(getattr(keyring_backend, name, None)) for name in required):
            raise TypeError("keyring_backend must implement the credential-store interface")
        if not isinstance(service_name, str) or not 1 <= len(service_name) <= 128:
            raise ValueError("invalid credential service name")
        self._keyring = keyring_backend
        self._service_name = service_name

    @staticmethod
    def _validate(device_id: str, token: str) -> None:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid device id")
        if (
            not isinstance(token, str) or not 20 <= len(token) <= 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in token)
        ):
            raise ValueError("invalid device credential")

    def save(self, device_id: str, token: str) -> None:
        """Persist a newly paired device token and verify the vault write."""
        self._validate(device_id, token)
        try:
            self._keyring.set_password(self._service_name, device_id, token)
            stored = self._keyring.get_password(self._service_name, device_id)
        except Exception as exc:
            raise RuntimeError("OS credential store unavailable") from exc
        if stored != token:
            raise RuntimeError("OS credential store verification failed")

    def get(self, device_id: str) -> str | None:
        """Retrieve one paired-device token; never return malformed vault data."""
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid device id")
        try:
            token = self._keyring.get_password(self._service_name, device_id)
        except Exception as exc:
            raise RuntimeError("OS credential store unavailable") from exc
        if token is None:
            return None
        self._validate(device_id, token)
        return token

    def delete(self, device_id: str) -> bool:
        """Remove one device token after cloud-side revocation succeeds."""
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid device id")
        try:
            existing = self._keyring.get_password(self._service_name, device_id)
            if existing is None:
                return False
            self._keyring.delete_password(self._service_name, device_id)
            return True
        except Exception as exc:
            raise RuntimeError("OS credential store unavailable") from exc


@dataclass(frozen=True)
class RemoteYukiSession:
    """Cloud session returned by the authenticated API; token is never shown in repr."""

    owner_id: str
    username: str
    role: str
    expires_at: str
    access_token: str = field(repr=False, compare=False)


class RemoteYukiOwnerClient:
    """Small synchronous HTTPS client for pairing and owner-scoped inference.

    The owner token comes from an authenticated cloud owner session. Paired
    device execution uses automation.remote_inference_client instead; this
    object never persists credentials.
    """

    def __init__(
        self,
        base_url: str,
        *,
        owner_token: str | None = None,
        timeout: float = 10.0,
        transport: Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]] | None = None,
    ):
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or parsed.path not in ("", "/")
        ):
            raise ValueError("remote Yuki base URL must be an HTTPS origin")
        if not 1 <= len(base_url) <= 2048:
            raise ValueError("invalid remote Yuki base URL")
        if type(timeout) not in (int, float) or not 1 <= timeout <= 60:
            raise ValueError("timeout must be between 1 and 60 seconds")
        if owner_token is not None and (
            not isinstance(owner_token, str) or not 20 <= len(owner_token) <= 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in owner_token)
        ):
            raise ValueError("invalid owner credential")
        self.base_url = base_url.rstrip("/")
        self.owner_token = owner_token
        self.timeout = float(timeout)
        self._transport = transport or self._https_transport

    @staticmethod
    def _https_transport(method, url, headers, body, timeout):
        opener = build_opener(_NoRedirect(),)
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with opener.open(request, timeout=timeout) as response:
                status = response.status
                payload = response.read(_MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            status = exc.code
            payload = exc.read(_MAX_RESPONSE_BYTES + 1)
        except (URLError, TimeoutError, ssl.SSLError, OSError) as exc:
            raise RemoteYukiError(0, "transport_unavailable") from exc
        if len(payload) > _MAX_RESPONSE_BYTES:
            raise RemoteYukiError(status, "response_too_large")
        return status, payload

    def _request(self, method: str, path: str, *, token: str | None, payload=None):
        if not path.startswith("/") or ".." in path.split("/"):
            raise ValueError("invalid API path")
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if len(body) > _MAX_REQUEST_BYTES:
                raise ValueError("request_too_large")
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        status, raw = self._transport(method, self.base_url + path, headers, body, self.timeout)
        try:
            result = _decode_object(raw) if raw else {}
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError, RecursionError) as exc:
            raise RemoteYukiError(status, "invalid_server_response") from exc
        if not 200 <= status < 300:
            code = result.get("error", "request_rejected")
            if not isinstance(code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
                code = "request_rejected"
            raise RemoteYukiError(status, code)
        return result

    def login(self, username: str, password: str) -> RemoteYukiSession:
        """Authenticate directly with the configured Yuki API; never persist the password."""
        if not isinstance(username, str) or not username.strip() or len(username) > 128:
            raise ValueError("invalid_username")
        if not isinstance(password, str) or not 12 <= len(password) <= 1024:
            raise ValueError("invalid_password")
        value = self._request(
            "POST", "/v1/auth/login", token=None,
            payload={"username": username.strip(), "password": password},
        )
        user = value.get("user")
        token = value.get("access_token")
        expires_at = value.get("expires_at")
        if (
            value.get("token_type") != "Bearer"
            or not isinstance(user, dict)
            or not isinstance(user.get("user_id"), str)
            or not isinstance(user.get("username"), str)
            or not isinstance(user.get("role"), str)
            or not isinstance(token, str) or not 20 <= len(token) <= 256
            or not isinstance(expires_at, str)
        ):
            raise RemoteYukiError(200, "invalid_server_response")
        self.owner_token = token
        return RemoteYukiSession(
            owner_id=user["user_id"], username=user["username"],
            role=user["role"], expires_at=expires_at, access_token=token,
        )

    def logout(self) -> bool:
        """Revoke the current cloud session and clear its in-memory bearer token."""
        token = self._require_owner()
        self._request("POST", "/v1/auth/logout", token=token)
        self.owner_token = None
        return True

    def create_pairing_challenge(self) -> dict[str, Any]:
        """Create an owner-authenticated one-time challenge for a new device."""
        return self._request("POST", "/v1/devices/pairing-challenges",
                             token=self._require_owner(), payload={})

    def pair_device(self, code: str, name: str) -> dict[str, Any]:
        """Exchange a short-lived challenge for a device token; caller must vault it."""
        if not isinstance(code, str) or not 20 <= len(code) <= 128:
            raise ValueError("invalid pairing code")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError("invalid device name")
        return self._request("POST", "/v1/devices/pair", token=None,
                             payload={"code": code, "name": name.strip()})

    def list_devices(self) -> list[dict[str, Any]]:
        value = self._request("GET", "/v1/devices", token=self._require_owner())
        devices = value.get("devices")
        if not isinstance(devices, list):
            raise RemoteYukiError(200, "invalid_server_response")
        return devices

    def revoke_device(self, device_id: str) -> bool:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid device id")
        self._request("DELETE", "/v1/devices/" + device_id, token=self._require_owner())
        return True

    def submit_inference(self, *, model_id: str, device_id: str, input_text: str) -> dict[str, Any]:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("invalid device id")
        if not isinstance(model_id, str) or not _MODEL_ID.fullmatch(model_id):
            raise ValueError("invalid model id")
        if not isinstance(input_text, str) or not input_text.strip() or len(input_text.encode("utf-8")) > 64_000:
            raise ValueError("input text must contain 1-64000 UTF-8 bytes")
        value = self._request(
            "POST", "/v1/inference/jobs", token=self._require_owner(),
            payload={"model_id": model_id, "device_id": device_id, "input_text": input_text},
        )
        job = value.get("job")
        if not isinstance(job, dict):
            raise RemoteYukiError(200, "invalid_server_response")
        return job

    def get_inference(self, job_id: str) -> dict[str, Any]:
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise ValueError("invalid job id")
        value = self._request("GET", "/v1/inference/jobs/" + job_id, token=self._require_owner())
        job = value.get("job")
        if not isinstance(job, dict):
            raise RemoteYukiError(200, "invalid_server_response")
        return job

    def list_inference_jobs(self) -> list[dict[str, Any]]:
        """List bounded owner-scoped job summaries without fetching result bodies."""
        value = self._request("GET", "/v1/inference/jobs", token=self._require_owner())
        jobs = value.get("jobs")
        if not isinstance(jobs, list) or len(jobs) > 100:
            raise RemoteYukiError(200, "invalid_server_response")
        if any(not isinstance(job, dict) for job in jobs):
            raise RemoteYukiError(200, "invalid_server_response")
        return jobs

    def cancel_inference(self, job_id: str) -> bool:
        """Cancel an active owner-scoped job; the server returns 404 for unknown jobs."""
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise ValueError("invalid job id")
        self._request(
            "POST", "/v1/inference/jobs/" + job_id + "/cancel",
            token=self._require_owner(), payload={},
        )
        return True

    def _require_owner(self) -> str:
        if self.owner_token is None:
            raise PermissionError("An authenticated Yuki owner session is required.")
        return self.owner_token
