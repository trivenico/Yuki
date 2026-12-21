"""Authenticated HTTP surface for paired-device inference jobs."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from core.device_pairing import DevicePairingError, DevicePairingService
from core.inference_jobs import InferenceJobService
from core.device_agent import DeviceAgentService, heartbeat_to_dict
from api.request_body import RequestBodyTooLarge, read_json_object

_MAX_BODY = 70_000

_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class AuthenticatedInferenceAPI:
    """Route inference/device operations while delegating all other traffic.

    Browser sessions and device bearer credentials are deliberately separate.
    Owner IDs always come from the resolved browser session, never request data.
    """

    def __init__(self, app, auth_service, pairing: DevicePairingService,
                 jobs: InferenceJobService, device_agent: DeviceAgentService | None = None):
        if not isinstance(pairing, DevicePairingService):
            raise TypeError("pairing must be a DevicePairingService")
        if not isinstance(jobs, InferenceJobService):
            raise TypeError("jobs must be an InferenceJobService")
        self.app = app
        self.auth = auth_service
        self.pairing = pairing
        if device_agent is not None and not isinstance(device_agent, DeviceAgentService):
            raise TypeError("device_agent_must_be_device_agent_service")
        if device_agent is not None and (
            device_agent.pairing is not pairing or device_agent.reservation_service is not jobs.reservation_service
        ):
            raise ValueError("device_agent_must_share_pairing_and_reservation_services")
        self.jobs = jobs
        self.device_agent = device_agent

    def __getattr__(self, name):
        """Preserve the wrapped conversation API's existing runtime surface."""
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method, path = scope.get("method", "GET").upper(), scope.get("path", "/")
        if not path.startswith("/v1/devices") and not path.startswith("/v1/inference"):
            await self.app(scope, receive, send)
            return
        try:
            if path == "/v1/devices/heartbeat" and method == "POST":
                if self.device_agent is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                token = self._bearer(scope)
                if token is None:
                    return await self._respond(send, 401, {"error": "device_authentication_required"})
                payload = await self._body(receive)
                if set(payload) != {"sequence", "status", "capabilities"}:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    heartbeat = await asyncio.to_thread(
                        self.device_agent.heartbeat, token,
                        sequence=payload["sequence"], status=payload["status"],
                        capabilities=payload["capabilities"],
                    )
                except PermissionError:
                    return await self._respond(send, 401, {"error": "invalid_device_credential"})
                except ValueError as exc:
                    status = 409 if str(exc) == "stale_heartbeat" else 400
                    return await self._respond(send, status, {"error": str(exc)[:80]})
                return await self._respond(send, 200, {"heartbeat": heartbeat_to_dict(heartbeat)})

            if path == "/v1/devices/capacity/reconcile" and method == "POST":
                if self.device_agent is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                token = self._bearer(scope)
                if token is None:
                    return await self._respond(send, 401, {"error": "device_authentication_required"})
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    replayed = await asyncio.to_thread(self.device_agent.retry_pending_capacity, token)
                except PermissionError:
                    return await self._respond(send, 401, {"error": "invalid_device_credential"})
                return await self._respond(send, 200, {"replayed": replayed})

            if path == "/v1/devices/pair" and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"code", "name"} or not all(
                    isinstance(payload.get(k), str) for k in ("code", "name")
                ):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                peer = scope.get("client")
                peer_identity = (
                    peer[0] if isinstance(peer, (tuple, list)) and peer
                    and isinstance(peer[0], str) and peer[0]
                    else "unknown-peer"
                )
                allowed = await asyncio.to_thread(
                    self.pairing.allow_pairing_attempt, "pair", peer_identity
                )
                if not allowed:
                    return await self._respond(send, 429, {"error": "pairing_rate_limited"})
                try:
                    credential = await asyncio.to_thread(
                        self.pairing.pair_device, payload["code"], payload["name"]
                    )
                except (DevicePairingError, ValueError):
                    return await self._respond(send, 401, {"error": "invalid_pairing_challenge"})
                return await self._respond(send, 201, {
                    "device_token": credential.token,
                    "device": self._device(credential.device),
                })

            worker_claim = path in {"/v1/inference/claim", "/v1/inference/worker/jobs/claim"}
            worker_completion = re.fullmatch(
                r"/v1/inference/(?:worker/jobs/|jobs/)?([0-9a-f]{32})/complete", path
            )
            worker_renewal = re.fullmatch(
                r"/v1/inference/worker/jobs/([0-9a-f]{32})/renew", path
            )
            if path.startswith("/v1/inference/worker/") or worker_claim or worker_completion or worker_renewal:
                token = self._bearer(scope)
                if token is None:
                    return await self._respond(send, 401, {"error": "device_authentication_required"})
                if worker_claim and method == "POST":
                    payload = await self._body(receive)
                    if payload:
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    try:
                        job = await asyncio.to_thread(self.jobs.claim_next, token)
                    except PermissionError:
                        return await self._respond(send, 401, {"error": "invalid_device_credential"})
                    if job is None:
                        return await self._respond(send, 200, {"job": None})
                    return await self._respond(send, 200, {"job": {
                        "job_id": job.job_id, "model_id": job.model_id,
                        "input_text": job.input_text,
                        "lease_expires_at": job.lease_expires_at,
                        "lease_token": job.lease_token,
                    }})
                if worker_renewal and method == "POST":
                    payload = await self._body(receive)
                    if set(payload) != {"lease_token"} or not isinstance(payload["lease_token"], str):
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    try:
                        renewed = await asyncio.to_thread(
                            self.jobs.renew_job_lease, token, worker_renewal.group(1),
                            lease_token=payload["lease_token"],
                        )
                    except PermissionError:
                        return await self._respond(send, 401, {"error": "invalid_device_credential"})
                    except ValueError:
                        return await self._respond(send, 400, {"error": "invalid_lease_token"})
                    if not renewed:
                        return await self._respond(send, 409, {"error": "lease_rejected"})
                    return await self._respond(send, 200, {"renewed": True})

                match = worker_completion
                if match and method == "POST":
                    payload = await self._body(receive)
                    if set(payload) not in ({"lease_token", "result_text"}, {"lease_token", "error_code"}):
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    if ("result_text" in payload and
                            (not isinstance(payload["result_text"], str) or
                             len(payload["result_text"].encode("utf-8")) > 20_000)):
                        return await self._respond(send, 413, {"error": "result_too_large"})
                    try:
                        job = await asyncio.to_thread(
                            self.jobs.complete_job, token, match.group(1),
                            lease_token=payload["lease_token"],
                            result_text=payload.get("result_text"),
                            error_code=payload.get("error_code"),
                        )
                    except PermissionError:
                        return await self._respond(send, 401, {"error": "invalid_device_credential"})
                    except LookupError:
                        return await self._respond(send, 404, {"error": "not_found"})
                    except ValueError:
                        return await self._respond(send, 409, {"error": "lease_rejected"})
                    return await self._respond(send, 200, {"job": job.public_dict()})
                return await self._respond(send, 404, {"error": "not_found"})

            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if path == "/v1/devices/pairing-challenges" and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                peer = scope.get("client")
                peer_identity = (
                    peer[0] if isinstance(peer, (tuple, list)) and peer
                    and isinstance(peer[0], str) and peer[0]
                    else "unknown-peer"
                )
                # Challenge issuance is bounded independently per owner and
                # per transport peer. Do not trust forwarded headers here:
                # only the ASGI server's authenticated client address is used.
                allowed = await asyncio.to_thread(
                    self.pairing.allow_pairing_attempt, "challenge-ip", peer_identity
                )
                if allowed:
                    allowed = await asyncio.to_thread(
                        self.pairing.allow_pairing_attempt, "challenge", user.user_id
                    )
                if not allowed:
                    return await self._respond(send, 429, {"error": "pairing_rate_limited"})
                challenge = await asyncio.to_thread(
                    self.pairing.create_pairing_challenge, user.user_id
                )
                return await self._respond(send, 201, {
                    "code": challenge.code, "expires_at": challenge.expires_at,
                })

            if path == "/v1/devices" and method == "GET":
                devices = await asyncio.to_thread(self.pairing.list_devices, user.user_id)
                return await self._respond(send, 200, {
                    "devices": [self._device(d) for d in devices],
                })

            if path == "/v1/devices/heartbeats" and method == "GET":
                if self.device_agent is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                heartbeats = await asyncio.to_thread(self.device_agent.list_devices, user.user_id)
                return await self._respond(send, 200, {
                    "heartbeats": [heartbeat_to_dict(item) for item in heartbeats],
                })

            match = re.fullmatch(r"/v1/devices/([^/]+)", path)
            if match and method == "DELETE":
                if not _DEVICE_ID.fullmatch(match.group(1)):
                    return await self._respond(send, 404, {"error": "not_found"})
                revoked = await asyncio.to_thread(
                    self.pairing.revoke_device, user.user_id, match.group(1)
                )
                if revoked:
                    # Device revocation and inference-job cancellation are
                    # committed atomically by DevicePairingService. Resource
                    # reservations live in a separate SQLite ledger, so finish
                    # the durable saga before acknowledging DELETE whenever the
                    # optional ledger is configured. The callback is idempotent;
                    # the host reconciler remains the crash-recovery fallback.
                    reservations = self.jobs.reservation_service
                    release = (
                        reservations.revoke_device_reservations
                        if reservations is not None
                        else (lambda _owner_id, _device_id: None)
                    )
                    await asyncio.to_thread(
                        self.pairing.complete_device_revocation,
                        user.user_id, match.group(1), release,
                    )
                return await self._respond(send, 200 if revoked else 404,
                                           {"revoked": True} if revoked else {"error": "not_found"})

            if path == "/v1/inference/jobs" and method == "POST":
                payload = await self._body(receive)
                base_fields = {"model_id", "device_id", "input_text"}
                reservation_fields = {
                    "memory_bytes", "cpu_millicores", "gpu_memory_bytes", "idempotency_key",
                }
                reserved = self.jobs.reservation_service is not None
                expected = base_fields | reservation_fields if reserved else base_fields
                if set(payload) != expected or not all(
                    isinstance(payload.get(k), str) for k in base_fields
                ):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    if reserved:
                        job = await asyncio.to_thread(
                            self.jobs.create_reserved_job, user.user_id,
                            model_id=payload["model_id"], device_id=payload["device_id"],
                            input_text=payload["input_text"],
                            memory_bytes=payload["memory_bytes"],
                            cpu_millicores=payload["cpu_millicores"],
                            gpu_memory_bytes=payload["gpu_memory_bytes"],
                            idempotency_key=payload["idempotency_key"],
                        )
                    else:
                        job = await asyncio.to_thread(
                            self.jobs.create_job, user.user_id,
                            model_id=payload["model_id"], device_id=payload["device_id"],
                            input_text=payload["input_text"],
                        )
                except PermissionError:
                    return await self._respond(send, 404, {"error": "device_not_found"})
                except ValueError as exc:
                    return await self._respond(send, 409, {"error": str(exc)[:80]})
                return await self._respond(send, 201, {"job": job.public_dict()})

            if path == "/v1/inference/jobs" and method == "GET":
                jobs = await asyncio.to_thread(self.jobs.list_jobs, user.user_id)
                return await self._respond(send, 200, {
                    "jobs": [self._job_summary(job) for job in jobs],
                })

            match = re.fullmatch(r"/v1/inference/jobs/([0-9a-f]{32})(/cancel)?", path)
            if match and method == "GET" and not match.group(2):
                job = await asyncio.to_thread(self.jobs.get_job, user.user_id, match.group(1))
                return await self._respond(send, 200 if job else 404,
                                           {"job": job.public_dict()} if job else {"error": "not_found"})
            if match and method == "POST" and match.group(2) == "/cancel":
                cancelled = await asyncio.to_thread(
                    self.jobs.cancel_job, user.user_id, match.group(1)
                )
                return await self._respond(send, 200 if cancelled else 404,
                                           {"cancelled": True} if cancelled else {"error": "not_found"})
            return await self._respond(send, 404, {"error": "not_found"})
        except RequestBodyTooLarge:
            return await self._respond(send, 413, {"error": "request_body_too_large"})
        except (ValueError, TypeError):
            return await self._respond(send, 400, {"error": "invalid_request"})
        except Exception:
            return await self._respond(send, 500, {"error": "internal_error"})

    async def _user(self, scope):
        token = self._bearer(scope)
        if token is None:
            return None
        return await asyncio.to_thread(self.auth.resolve_session, token)

    @staticmethod
    def _bearer(scope):
        authorization = [v for k, v in scope.get("headers", [])
                         if isinstance(k, bytes) and k.lower() == b"authorization"
                         and isinstance(v, bytes)]
        if len(authorization) != 1:
            return None
        raw = authorization[0].decode("latin-1")
        scheme, sep, token = raw.partition(" ")
        if (not sep or scheme.lower() != "bearer" or not token
                or token != token.strip() or any(ch.isspace() for ch in token)
                or not 20 <= len(token) <= 256):
            return None
        return token

    @staticmethod
    def _job_summary(job):
        """Keep collection responses small; fetch an individual job for its result."""
        value = job.public_dict()
        value.pop("result_text", None)
        return value

    @staticmethod
    def _device(device):
        return {
            "device_id": device.device_id, "name": device.name,
            "created_at": device.created_at, "last_seen_at": device.last_seen_at,
        }

    @staticmethod
    async def _body(receive):
        return await read_json_object(receive, _MAX_BODY)

    @staticmethod
    async def _respond(send, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"cache-control", b"no-store"),
            (b"x-content-type-options", b"nosniff"),
        ]})
        await send({"type": "http.response.body", "body": body})
