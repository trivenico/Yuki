"""Authenticated HTTP surface for paired-device inference jobs."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from core.http_auth import bearer_token_from_scope
from api.request_body import RequestBodyTooLarge, read_json_object
from core.device_agent import DeviceAgentService, heartbeat_to_dict
from core.device_pairing import DevicePairingError, DevicePairingService, PairingRateLimited
from core.inference_jobs import InferenceJobService
from core.device_resource_reservations import CapacityUnavailable, DeviceResourceReservationService, StaleReservation

_MAX_BODY = 70_000
_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _utf8_text_size(value: str, maximum_bytes: int) -> int | None:
    """Return encoded size, or None for unencodable text; bound allocation."""
    if len(value) > maximum_bytes:
        return maximum_bytes + 1
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return None


class AuthenticatedInferenceAPI:
    """Route inference/device operations while delegating all other traffic.

    Browser sessions and device bearer credentials are deliberately separate.
    Owner IDs always come from the resolved browser session, never request data.
    """

    def __init__(self, app, auth_service, pairing: DevicePairingService,
                 jobs: InferenceJobService, device_agent: DeviceAgentService | None = None,
                 reservation_service: DeviceResourceReservationService | None = None,
                 *, allow_unreserved_legacy: bool = False):
        if not isinstance(pairing, DevicePairingService):
            raise TypeError("pairing must be a DevicePairingService")
        if not isinstance(jobs, InferenceJobService):
            raise TypeError("jobs must be an InferenceJobService")
        if jobs.pairing is not pairing:
            raise ValueError("inference_jobs_must_use_configured_device_pairing_service")
        self.app = app
        self.auth = auth_service
        self.pairing = pairing
        self.jobs = jobs
        if device_agent is not None and not isinstance(device_agent, DeviceAgentService):
            raise TypeError("device_agent must be a DeviceAgentService")
        if device_agent is not None and device_agent.pairing is not pairing:
            raise ValueError("device_agent must use the configured device_pairing service")
        self.device_agent = device_agent
        if type(allow_unreserved_legacy) is not bool:
            raise TypeError("allow_unreserved_legacy must be a boolean")
        if reservation_service is None:
            if jobs.reservation_service is not None:
                raise ValueError("exact_reservation_service_required")
            if not allow_unreserved_legacy:
                raise ValueError("reservation_service_required_for_inference_api")
        elif allow_unreserved_legacy:
            raise ValueError("legacy_unreserved_mode_cannot_use_reservation_service")
        if reservation_service is not None:
            if not isinstance(reservation_service, DeviceResourceReservationService):
                raise TypeError("reservation_service must be a DeviceResourceReservationService")
            if reservation_service.pairing_service is not pairing:
                raise ValueError("reservation_service must use the configured device_pairing service")
            if reservation_service.auth_service is not auth_service:
                raise ValueError("reservation_service must use the configured auth_service")
            if not jobs.reservation_journal_encrypted:
                raise ValueError("reservation_service requires an encrypted inference reservation journal")
            if jobs.reservation_service is not reservation_service:
                raise ValueError("inference_jobs_must_use_exact_reservation_service")
        self.reservation_service = reservation_service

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
            if path == "/v1/devices/pair" and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"code", "name"} or not all(
                    isinstance(payload.get(k), str) for k in ("code", "name")
                ):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    peer = scope.get("client")
                    peer_host = peer[0] if isinstance(peer, (tuple, list)) and peer else "unknown"
                    credential = await asyncio.to_thread(
                        self.pairing.pair_device, payload["code"], payload["name"],
                        rate_limit_key=str(peer_host),
                    )
                except PairingRateLimited:
                    return await self._respond(send, 429, {"error": "pairing_rate_limited"})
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
            if path.startswith("/v1/inference/worker/") or worker_claim or worker_completion:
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
                renewal = worker_renewal
                if renewal and method == "POST":
                    payload = await self._body(receive)
                    if set(payload) != {"lease_token"} or not isinstance(payload.get("lease_token"), str):
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    try:
                        job = await asyncio.to_thread(
                            self.jobs.renew_job_lease, token, renewal.group(1),
                            lease_token=payload["lease_token"],
                        )
                    except PermissionError:
                        return await self._respond(send, 401, {"error": "invalid_device_credential"})
                    except LookupError:
                        return await self._respond(send, 404, {"error": "not_found"})
                    except (ValueError, StaleReservation):
                        return await self._respond(send, 409, {"error": "lease_rejected"})
                    return await self._respond(send, 200, {
                        "job_id": job.job_id, "lease_expires_at": job.lease_expires_at,
                    })
                match = worker_completion
                if match and method == "POST":
                    payload = await self._body(receive)
                    if set(payload) not in ({"lease_token", "result_text"}, {"lease_token", "error_code"}):
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    if (not isinstance(payload["lease_token"], str) or
                            not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", payload["lease_token"])):
                        return await self._respond(send, 400, {"error": "invalid_request"})
                    if "result_text" in payload:
                        if not isinstance(payload["result_text"], str):
                            return await self._respond(send, 400, {"error": "invalid_request"})
                        result_size = _utf8_text_size(payload["result_text"], 20_000)
                        if result_size is None:
                            return await self._respond(send, 400, {"error": "invalid_request"})
                        if result_size > 20_000:
                            return await self._respond(send, 413, {"error": "result_too_large"})
                    if ("error_code" in payload and
                            (not isinstance(payload["error_code"], str) or
                             not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", payload["error_code"]))):
                        return await self._respond(send, 400, {"error": "invalid_request"})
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
                    except (ValueError, StaleReservation):
                        return await self._respond(send, 409, {"error": "lease_rejected"})
                    return await self._respond(send, 200, {"job": job.public_dict()})
                return await self._respond(send, 404, {"error": "not_found"})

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
                except CapacityUnavailable:
                    return await self._respond(send, 409, {"error": "capacity_update_deferred"})
                except ValueError:
                    return await self._respond(send, 409, {"error": "heartbeat_rejected"})
                return await self._respond(send, 200, {"heartbeat": heartbeat_to_dict(heartbeat)})

            user = await self._user(scope)
            if user is None:
                return await self._respond(send, 401, {"error": "authentication_required"})

            if path == "/v1/devices/registry/history" and method == "GET":
                if self.device_agent is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                records = await asyncio.to_thread(
                    self.device_agent.list_device_history, user.user_id
                )
                return await self._respond(send, 200, {"devices": records})

            if path == "/v1/devices/registry" and method == "GET":
                if self.device_agent is None:
                    return await self._respond(send, 404, {"error": "not_found"})
                records = await asyncio.to_thread(self.device_agent.list_devices, user.user_id)
                return await self._respond(send, 200, {
                    "devices": [heartbeat_to_dict(item) for item in records],
                })

            if path == "/v1/devices/pairing-challenges" and method == "POST":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                try:
                    challenge = await asyncio.to_thread(
                        self.pairing.create_pairing_challenge, user.user_id
                    )
                except PairingRateLimited:
                    return await self._respond(send, 429, {"error": "pairing_rate_limited"})
                return await self._respond(send, 201, {
                    "code": challenge.code, "expires_at": challenge.expires_at,
                })

            if path == "/v1/devices" and method == "GET":
                devices = await asyncio.to_thread(self.pairing.list_devices, user.user_id)
                return await self._respond(send, 200, {
                    "devices": [self._device(d) for d in devices],
                })

            match = re.fullmatch(r"/v1/devices/([^/]+)", path)
            if match and method == "DELETE":
                if not _DEVICE_ID.fullmatch(match.group(1)):
                    return await self._respond(send, 404, {"error": "not_found"})
                revoke = self.device_agent.revoke_device if self.device_agent is not None else self.pairing.revoke_device
                revoked = await asyncio.to_thread(
                    revoke, user.user_id, match.group(1)
                )
                return await self._respond(send, 200 if revoked else 404,
                                           {"revoked": True} if revoked else {"error": "not_found"})

            if path == "/v1/inference/jobs" and method == "POST":
                payload = await self._body(receive)
                if set(payload) != {"model_id", "device_id", "input_text"} or not all(
                    isinstance(payload.get(k), str) for k in ("model_id", "device_id", "input_text")
                ):
                    return await self._respond(send, 400, {"error": "invalid_request"})
                # The production host injects a reservation-bound job service.
                # Until authenticated queued-job reserve/bind orchestration is
                # available, accepting an unbound job would create work that
                # claim_next() correctly refuses to dispatch.
                if self.reservation_service is not None:
                    return await self._respond(send, 503, {
                        "error": "reservation_bound_admission_unavailable",
                    })
                try:
                    job = await asyncio.to_thread(
                        self.jobs.create_job, user.user_id,
                        model_id=payload["model_id"], device_id=payload["device_id"],
                        input_text=payload["input_text"],
                    )
                except PermissionError:
                    return await self._respond(send, 404, {"error": "device_not_found"})
                except ValueError:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                return await self._respond(send, 201, {"job": job.public_dict()})

            if path == "/v1/inference/jobs" and method == "GET":
                jobs = await asyncio.to_thread(self.jobs.list_jobs, user.user_id)
                return await self._respond(send, 200, {
                    "jobs": [self._job_summary(job) for job in jobs],
                })

            match = re.fullmatch(r"/v1/inference/jobs/([0-9a-f]{32})(/(?:cancel|retry))?", path)
            if match and method == "GET" and not match.group(2):
                job = await asyncio.to_thread(self.jobs.get_job, user.user_id, match.group(1))
                return await self._respond(send, 200 if job else 404,
                                           {"job": self._owner_job(job)} if job else {"error": "not_found"})
            if match and method == "POST" and match.group(2) == "/cancel":
                cancelled = await asyncio.to_thread(
                    self.jobs.cancel_job, user.user_id, match.group(1)
                )
                if cancelled and self.reservation_service is not None:
                    try:
                        recovery = await asyncio.to_thread(
                            self.jobs.reconcile_pending_reservation_releases,
                            self.reservation_service, limit=100,
                        )
                    except Exception:
                        # Cancellation is already durable. If release reconciliation
                        # fails or its outcome is unknown, report the pending cleanup
                        # rather than an ambiguous 500 that could invite unsafe retries.
                        return await self._respond(send, 503, {
                            "cancelled": True, "reservation_release_pending": True,
                        })
                    if recovery["remaining"]:
                        return await self._respond(send, 503, {
                            "cancelled": True, "reservation_release_pending": True,
                        })
                return await self._respond(send, 200 if cancelled else 404,
                                           {"cancelled": True} if cancelled else {"error": "not_found"})
            if match and method == "POST" and match.group(2) == "/retry":
                payload = await self._body(receive)
                if payload:
                    return await self._respond(send, 400, {"error": "invalid_request"})
                # Production workers only claim jobs with an exact reservation
                # binding. Do not create an undispatchable retry until the
                # authenticated reserve/bind orchestration is implemented.
                if self.reservation_service is not None:
                    return await self._respond(send, 503, {
                        "error": "reservation_bound_admission_unavailable",
                    })
                try:
                    retry = await asyncio.to_thread(
                        self.jobs.retry_job, user.user_id, match.group(1)
                    )
                except LookupError:
                    return await self._respond(send, 404, {"error": "not_found"})
                except PermissionError:
                    return await self._respond(send, 409, {"error": "device_unavailable"})
                except ValueError:
                    return await self._respond(send, 409, {"error": "retry_not_allowed"})
                return await self._respond(send, 201, {"job": retry.public_dict()})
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
        return bearer_token_from_scope(scope)

    @staticmethod
    def _owner_job(job):
        """Expose a completed result only on the authenticated owner's detail route."""
        value = job.public_dict()
        value["result_text"] = job.result_text
        return value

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
