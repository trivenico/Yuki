"""Authenticated HTTPS client for Yuki's cloud device and inference APIs.

Credentials are supplied by the caller and retained only in memory. This module
never writes tokens to disk, follows redirects, retries credential-bearing
requests, or permits clear-text HTTP endpoints.
"""
from __future__ import annotations

import json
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


class RemoteYukiClient:
    """Small synchronous HTTPS client for pairing and owner-scoped inference.

    The owner token and device token are distinct credentials. Callers should
    source them from the authenticated session and OS credential vault; this
    object does not persist either credential.
    """

    def __init__(
        self,
        base_url: str,
        *,
        owner_token: str | None = None,
        device_token: str | None = None,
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
        for token in (owner_token, device_token):
            if token is not None and (
                not isinstance(token, str) or not 20 <= len(token) <= 256
                or any(ord(ch) < 33 or ord(ch) > 126 for ch in token)
            ):
                raise ValueError("invalid remote credential")
        self.base_url = base_url.rstrip("/")
        self.owner_token = owner_token
        self.device_token = device_token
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
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            raise RemoteYukiError(status, "invalid_server_response") from exc
        if not 200 <= status < 300:
            code = result.get("error", "request_rejected")
            if not isinstance(code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
                code = "request_rejected"
            raise RemoteYukiError(status, code)
        return result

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

    def claim_inference(self) -> dict[str, Any] | None:
        value = self._request("POST", "/v1/inference/worker/jobs/claim",
                              token=self._require_device(), payload={})
        job = value.get("job")
        if job is not None and not isinstance(job, dict):
            raise RemoteYukiError(200, "invalid_server_response")
        return job

    def complete_inference(
        self, job_id: str, *, lease_token: str,
        result_text: str | None = None, error_code: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise ValueError("invalid job id")
        if (result_text is None) == (error_code is None):
            raise ValueError("provide exactly one result_text or error_code")
        if not isinstance(lease_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", lease_token):
            raise ValueError("invalid lease token")
        if result_text is not None and (
            not isinstance(result_text, str) or len(result_text.encode("utf-8")) > 20_000
        ):
            raise ValueError("result text exceeds the 20000-byte API limit")
        if error_code is not None and (
            not isinstance(error_code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error_code)
        ):
            raise ValueError("invalid error code")
        payload = {"lease_token": lease_token}
        if result_text is not None:
            payload["result_text"] = result_text
        else:
            payload["error_code"] = error_code
        value = self._request(
            "POST", f"/v1/inference/worker/jobs/{job_id}/complete",
            token=self._require_device(), payload=payload,
        )
        job = value.get("job")
        if not isinstance(job, dict):
            raise RemoteYukiError(200, "invalid_server_response")
        return job

    def _require_owner(self) -> str:
        if self.owner_token is None:
            raise PermissionError("An authenticated Yuki owner session is required.")
        return self.owner_token

    def _require_device(self) -> str:
        if self.device_token is None:
            raise PermissionError("A paired Yuki device credential is required.")
        return self.device_token
