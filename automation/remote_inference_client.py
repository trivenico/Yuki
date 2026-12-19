"""Authenticated HTTPS client for executing inference jobs on a paired remote device.

The client talks only to Yuki's fixed inference endpoints. It rejects redirects,
uses a device bearer credential, bounds response bodies, and never logs secrets.
"""
from __future__ import annotations
from dataclasses import dataclass, field
import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

_MAX_REQUEST_BYTES = 70_000
_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("invalid_json_constant")


def _decode_object(raw):
    value = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_strict_object,
        parse_constant=_reject_constant,
    )
    if not isinstance(value, dict):
        raise ValueError("invalid_api_response")
    return value

@dataclass(frozen=True)
class RemoteInferenceJob:
    job_id: str
    model_id: str
    input_text: str
    lease_expires_at: str | None
    lease_token: str = field(repr=False, compare=False)

class RemoteInferenceJobClient:
    def __init__(self, base_url: str, device_token: str, *, lease_seconds: int = 120,
                 timeout: float = 15, max_response_bytes: int = 128_000):
        if not isinstance(base_url,str) or not base_url.strip():
            raise ValueError("invalid_api_url")
        parsed=urlsplit(base_url.strip().rstrip("/"))
        host=parsed.hostname
        loopback=host in {"localhost","127.0.0.1","::1"}
        if (parsed.scheme!="https" and not (parsed.scheme=="http" and loopback)
            or not host or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("","/")):
            raise ValueError("Yuki API must use HTTPS or loopback HTTP")
        if not isinstance(device_token,str) or not 20<=len(device_token)<=256:
            raise ValueError("invalid_device_credential")
        if type(lease_seconds) is not int or not 15<=lease_seconds<=3600:
            raise ValueError("invalid_lease_seconds")
        if isinstance(timeout,bool) or not isinstance(timeout,(int,float)) or not 1<=timeout<=60:
            raise ValueError("invalid_timeout")
        if type(max_response_bytes) is not int or not 1024<=max_response_bytes<=512_000:
            raise ValueError("invalid_response_limit")
        self.base_url=base_url.strip().rstrip("/")
        self.device_token=device_token
        self.lease_seconds=lease_seconds
        self.timeout=timeout
        self.max_response_bytes=max_response_bytes

    def _request(self,path,payload=None):
        data=None if payload is None else json.dumps(payload,separators=(",",":"),allow_nan=False).encode("utf-8")
        if data is not None and len(data)>_MAX_REQUEST_BYTES:
            raise ValueError("request_too_large")
        request=urllib.request.Request(self.base_url+path,data=data,method="POST",headers={
            "Authorization":"Bearer "+self.device_token,
            "Accept":"application/json",
            "Content-Type":"application/json",
        })
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,headers,newurl): return None
        try:
            with urllib.request.build_opener(NoRedirect()).open(request,timeout=self.timeout) as response:
                raw=response.read(self.max_response_bytes+1)
                if len(raw)>self.max_response_bytes: raise RuntimeError("response_too_large")
                try:
                    return _decode_object(raw)
                except (ValueError, UnicodeDecodeError, RecursionError):
                    raise RuntimeError("invalid_api_response") from None
        except urllib.error.HTTPError as exc:
            # Never include response bodies or request details in raised errors.
            if exc.code in (401,403): raise PermissionError("device_authentication_failed") from None
            if exc.code==404: raise LookupError("inference_job_not_found") from None
            if exc.code in (400,409): raise ValueError("inference_job_rejected") from None
            raise RuntimeError("Yuki inference API request failed") from None
        except (urllib.error.URLError,TimeoutError,OSError):
            raise RuntimeError("Yuki inference API unavailable or returned invalid data") from None

    def claim_next(self,device_token=None):
        if device_token is not None and device_token!=self.device_token:
            raise PermissionError("device_credential_mismatch")
        body=self._request("/v1/inference/claim")
        raw=body.get("job")
        if raw is None: return None
        if not isinstance(raw,dict) or set(raw)!={"job_id","model_id","input_text","lease_expires_at","lease_token"}:
            raise RuntimeError("invalid_claim_response")
        if (not isinstance(raw["job_id"],str) or not _JOB_ID.fullmatch(raw["job_id"])
            or not isinstance(raw["model_id"],str) or not _MODEL_ID.fullmatch(raw["model_id"])
            or not isinstance(raw["input_text"],str) or not raw["input_text"].strip()
            or len(raw["input_text"].encode("utf-8"))>64_000):
            raise RuntimeError("invalid_claim_response")
        if not isinstance(raw["lease_token"],str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}",raw["lease_token"]):
            raise RuntimeError("invalid_claim_response")
        if raw["lease_expires_at"] is not None and not isinstance(raw["lease_expires_at"],str):
            raise RuntimeError("invalid_claim_response")
        return RemoteInferenceJob(**raw)

    def complete_job(self,device_token,job_id,*,lease_token,result_text=None,error_code=None):
        if device_token!=self.device_token: raise PermissionError("device_credential_mismatch")
        if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
            raise ValueError("invalid_job_id")
        if (result_text is None)==(error_code is None): raise ValueError("provide_exactly_one_result_or_error")
        if result_text is not None and (not isinstance(result_text,str) or len(result_text.encode("utf-8"))>20_000):
            raise ValueError("result_too_large")
        if error_code is not None and (not isinstance(error_code,str) or not _ERROR_CODE.fullmatch(error_code)):
            raise ValueError("invalid_error_code")
        if not isinstance(lease_token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}",lease_token): raise ValueError("invalid_lease_token")
        body={"lease_token":lease_token,"result_text":result_text} if result_text is not None else {"lease_token":lease_token,"error_code":error_code}
        response=self._request(f"/v1/inference/jobs/{job_id}/complete",body)
        if not isinstance(response.get("job"),dict): raise RuntimeError("invalid_completion_response")
        return response["job"]
