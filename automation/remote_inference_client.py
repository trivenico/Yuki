"""Bounded HTTPS client for legacy or Ed25519-authenticated inference workers."""
from __future__ import annotations

from dataclasses import dataclass, field
import base64
import hashlib
import json
import re
import urllib.error
import urllib.request
from typing import Callable
from urllib.parse import urlsplit


@dataclass(frozen=True)
class RemoteInferenceJob:
    job_id: str
    model_id: str
    input_text: str
    lease_expires_at: str | None
    lease_token: str = field(repr=False, compare=False)


class RemoteInferenceJobClient:
    def __init__(
        self,
        base_url: str,
        device_token: str | None = None,
        *,
        device_id: str | None = None,
        signer: Callable[[bytes], bytes] | None = None,
        lease_seconds: int = 120,
        timeout: float = 15,
        max_response_bytes: int = 128_000,
    ):
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("invalid_api_url")
        parsed = urlsplit(base_url.strip().rstrip("/"))
        host = parsed.hostname
        loopback = host in {"localhost", "127.0.0.1", "::1"}
        if (
            parsed.scheme != "https" and not (parsed.scheme == "http" and loopback)
            or not host or parsed.username or parsed.password or parsed.query
            or parsed.fragment or parsed.path not in ("", "/")
        ):
            raise ValueError("Yuki API must use HTTPS or loopback HTTP")
        signed = device_id is not None or signer is not None
        if signed:
            if (
                device_token is not None or not isinstance(device_id, str)
                or not re.fullmatch(r"dev_[0-9a-f]{32}", device_id)
                or not callable(signer)
            ):
                raise ValueError("configure_signed_device_id_and_signer_without_bearer_token")
        elif not isinstance(device_token, str) or not 20 <= len(device_token) <= 256:
            raise ValueError("invalid_device_credential")
        if type(lease_seconds) is not int or not 15 <= lease_seconds <= 3600:
            raise ValueError("invalid_lease_seconds")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 60:
            raise ValueError("invalid_timeout")
        if type(max_response_bytes) is not int or not 1024 <= max_response_bytes <= 512_000:
            raise ValueError("invalid_response_limit")
        self.base_url = base_url.strip().rstrip("/")
        self.device_token = device_token
        self.device_id = device_id
        self.signer = signer
        self.signed_authentication = signed
        self.lease_seconds = lease_seconds
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes

    @classmethod
    def from_device_key_store(
        cls, base_url: str, device_id: str, key_store, **kwargs,
    ) -> "RemoteInferenceJobClient":
        """Compose signed transport with an OS-backed device key store."""
        signer_factory = getattr(key_store, "signer_for_device", None)
        if not callable(signer_factory):
            raise TypeError("device_key_store_must_provide_signer_for_device")
        signer = signer_factory(device_id)
        return cls(base_url, device_id=device_id, signer=signer, **kwargs)

    @staticmethod
    def _opener():
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        return urllib.request.build_opener(NoRedirect())

    def _read_json(self, request):
        try:
            with self._opener().open(request, timeout=self.timeout) as response:
                raw = response.read(self.max_response_bytes + 1)
                if len(raw) > self.max_response_bytes:
                    raise RuntimeError("response_too_large")
                body = json.loads(raw.decode("utf-8"))
                if not isinstance(body, dict):
                    raise RuntimeError("invalid_api_response")
                return body
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise PermissionError("device_authentication_failed") from None
            if exc.code == 404:
                raise LookupError("inference_job_not_found") from None
            if exc.code in (400, 409):
                raise ValueError("inference_job_rejected") from None
            if exc.code == 503:
                raise RuntimeError("Yuki device cryptography is unavailable") from None
            raise RuntimeError("Yuki inference API request failed") from None
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError):
            raise RuntimeError("Yuki inference API unavailable or returned invalid data") from None

    def _signed_headers(self, path: str, payload: dict) -> dict[str, str]:
        challenge_request = urllib.request.Request(
            self.base_url + f"/v1/devices/{self.device_id}/auth-challenges",
            data=b"{}",
            method="POST",
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        challenge = self._read_json(challenge_request)
        try:
            challenge_id = challenge["challenge_id"]
            message = base64.b64decode(challenge["message"], validate=True)
            if not isinstance(challenge_id, str) or not re.fullmatch(r"dch_[0-9a-f]{32}", challenge_id):
                raise ValueError
            if not isinstance(message, bytes) or len(message) != 131:
                raise ValueError
            canonical = json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
            context = (
                "POST\n" + path + "\n" + hashlib.sha256(canonical).hexdigest()
            ).encode("ascii")
            signature = self.signer(message + b"\x00HTTP\x00" + context)
            if not isinstance(signature, bytes) or len(signature) != 64:
                raise ValueError
        except Exception:
            raise RuntimeError("device_signing_failed_or_invalid_challenge") from None
        return {
            "X-Yuki-Device-ID": self.device_id,
            "X-Yuki-Challenge-ID": challenge_id,
            "X-Yuki-Device-Signature": base64.b64encode(signature).decode("ascii"),
        }

    def _request(self, path, payload=None):
        value = {} if payload is None else payload
        data = None if payload is None else json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.signed_authentication:
            headers.update(self._signed_headers(path, value))
        else:
            headers["Authorization"] = "Bearer " + self.device_token
        request = urllib.request.Request(
            self.base_url + path, data=data, method="POST", headers=headers,
        )
        return self._read_json(request)

    def claim_next(self, device_token=None):
        if device_token is not None and device_token != self.device_token:
            raise PermissionError("device_credential_mismatch")
        body = self._request("/v1/inference/claim")
        raw = body.get("job")
        if raw is None:
            return None
        if not isinstance(raw, dict) or set(raw) != {
            "job_id", "model_id", "input_text", "lease_expires_at", "lease_token"
        }:
            raise RuntimeError("invalid_claim_response")
        if not all(isinstance(raw[k], str) for k in ("job_id", "model_id", "input_text")):
            raise RuntimeError("invalid_claim_response")
        if not isinstance(raw["lease_token"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", raw["lease_token"]):
            raise RuntimeError("invalid_claim_response")
        if raw["lease_expires_at"] is not None and not isinstance(raw["lease_expires_at"], str):
            raise RuntimeError("invalid_claim_response")
        return RemoteInferenceJob(**raw)

    def complete_job(self, device_token, job_id, *, lease_token, result_text=None, error_code=None):
        if device_token != self.device_token:
            raise PermissionError("device_credential_mismatch")
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("invalid_job_id")
        if (result_text is None) == (error_code is None):
            raise ValueError("provide_exactly_one_result_or_error")
        if result_text is not None and (
            not isinstance(result_text, str) or len(result_text.encode("utf-8")) > 20_000
        ):
            raise ValueError("result_too_large")
        if error_code is not None and (
            not isinstance(error_code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error_code)
        ):
            raise ValueError("invalid_error_code")
        if not isinstance(lease_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", lease_token):
            raise ValueError("invalid_lease_token")
        body = (
            {"lease_token": lease_token, "result_text": result_text}
            if result_text is not None
            else {"lease_token": lease_token, "error_code": error_code}
        )
        response = self._request(f"/v1/inference/jobs/{job_id}/complete", body)
        if not isinstance(response.get("job"), dict):
            raise RuntimeError("invalid_completion_response")
        return response["job"]
