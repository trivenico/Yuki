"""Bounded local Ollama worker for authenticated, lease-fenced inference jobs.

The worker is deliberately pull-based: callers invoke run_once from an
application-managed process. It uses at most one bounded heartbeat thread for
the active claim and creates no subprocesses or listeners.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import threading
import time
from typing import Callable, Mapping, TYPE_CHECKING

from core.authorization import AuthorizationRequest, Principal
from core.authorization_gateway import AuthorizationGateway
from providers.ollama import OllamaProvider

if TYPE_CHECKING:
    from core.inference_jobs import InferenceJobService


@dataclass(frozen=True)
class WorkerRun:
    claimed: bool
    job_id: str | None
    status: str
    error_code: str | None = None


class LocalInferenceWorker:
    def __init__(
        self,
        jobs: InferenceJobService,
        device_token: str,
        providers: Mapping[str, OllamaProvider],
        *,
        max_output_bytes: int = 200_000,
        authorization_gateway: AuthorizationGateway,
        principal_for_device: Callable[[object], Principal],
        policy_revision: str | None = None,
        execution_timeout: float | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
        heartbeat_interval: float | None = None,
    ):
        if not callable(getattr(jobs, "claim_next", None)) or not callable(
            getattr(jobs, "complete_job", None)
        ):
            raise TypeError("jobs_must_provide_claim_and_completion")
        if type(getattr(jobs, "lease_seconds", None)) is not int:
            raise TypeError("jobs_must_expose_integer_lease_seconds")
        if not callable(getattr(jobs, "renew_job_lease", None)):
            raise TypeError("jobs_must_provide_authenticated_lease_renewal")
        pairing = getattr(jobs, "pairing", None)
        if not callable(getattr(pairing, "authenticate_device", None)):
            raise TypeError("jobs_must_expose_trusted_device_pairing_service")
        if not isinstance(device_token, str) or not 20 <= len(device_token) <= 256:
            raise ValueError("invalid_device_credential")
        if not isinstance(providers, Mapping) or not 1 <= len(providers) <= 32:
            raise ValueError("configure_between_1_and_32_model_providers")
        normalized: dict[str, OllamaProvider] = {}
        for model_id, provider in providers.items():
            if not isinstance(model_id, str) or not model_id.strip() or len(model_id) > 120:
                raise ValueError("invalid_model_allowlist_entry")
            if not isinstance(provider, OllamaProvider):
                raise TypeError("each_provider_must_be_an_OllamaProvider")
            if jobs.lease_seconds <= provider.timeout + 15:
                raise ValueError("job_lease_must_exceed_provider_timeout_by_15_seconds")
            normalized[model_id] = provider
        if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= 200_000:
            raise ValueError("invalid_max_output_bytes")
        if not isinstance(authorization_gateway, AuthorizationGateway):
            raise TypeError("a central AuthorizationGateway is required.")
        if not callable(principal_for_device):
            raise TypeError("a trusted paired-device principal resolver is required.")
        if (
            not isinstance(policy_revision, str) or not policy_revision.strip()
            or len(policy_revision) > 128
        ):
            raise ValueError("an exact policy_revision is required for paired-device inference.")
        self.jobs = jobs
        self.device_token = device_token
        self.providers = normalized
        self.max_output_bytes = max_output_bytes
        self.authorization_gateway = authorization_gateway
        self.principal_for_device = principal_for_device
        if execution_timeout is None:
            execution_timeout = min(90.0, float(jobs.lease_seconds - 5))
        if (isinstance(execution_timeout, bool)
                or not isinstance(execution_timeout, (int, float))
                or not 1 <= execution_timeout <= jobs.lease_seconds - 5):
            raise ValueError("execution_timeout_must_fit_inside_job_lease")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock_must_be_callable")
        self.policy_revision = policy_revision
        self.execution_timeout = float(execution_timeout)
        self.monotonic_clock = monotonic_clock
        if heartbeat_interval is None:
            heartbeat_interval = min(10.0, jobs.lease_seconds / 3.0)
        if (isinstance(heartbeat_interval, bool)
                or not isinstance(heartbeat_interval, (int, float))
                or heartbeat_interval <= 0
                or heartbeat_interval >= jobs.lease_seconds / 2.0):
            raise ValueError("heartbeat_interval_must_be_positive_and_below_half_lease")
        self.heartbeat_interval = float(heartbeat_interval)
        self._shutdown_event = threading.Event()
        self._run_lock = threading.Lock()
        self._state_lock = threading.Lock()

    def _principal(self):
        device = self.jobs.pairing.authenticate_device(self.device_token)
        if device is None:
            raise PermissionError("invalid_device_credential")
        principal = self.principal_for_device(device)
        if (
            not isinstance(principal, Principal)
            or principal.kind != "workload"
            or principal.principal_id != device.device_id
            or principal.tenant_id is None
            or principal.agent_id is None
        ):
            raise PermissionError("inference_worker_identity_invalid")
        return principal

    def _authorize(self, *, action: str, resource: str, task_id: str | None = None):
        self.authorization_gateway.require(AuthorizationRequest(
            principal=self._principal(),
            action=action,
            resource=resource,
            risk="high",
            task_id=task_id,
            expected_policy_revision=self.policy_revision,
        ))

    def _complete(self, job, *, result_text=None, error_code=None):
        if self._shutdown_event.is_set():
            raise _InferenceLeaseLost("inference_worker_shutdown")
        lease_token = getattr(job, "lease_token", None)
        if not isinstance(lease_token, str) or not 40 <= len(lease_token) <= 64:
            raise PermissionError("missing_current_job_lease")
        # Re-authenticate and re-authorize at the result/error persistence boundary.
        # Provider invocation approval is not a transferable grant to publish output.
        completion_intent = json.dumps({
            "job_id": job.job_id,
            "result_sha256": (
                hashlib.sha256(result_text.encode("utf-8")).hexdigest()
                if result_text is not None else None
            ),
            "error_code": error_code,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        completion_digest = hashlib.sha256(completion_intent).hexdigest()
        self._authorize(
            action="inference:complete",
            resource="inference-result:sha256:" + completion_digest,
            task_id=job.job_id,
        )
        # Serialize the final publication boundary with shutdown. If shutdown
        # wins this lock, no result/error write may follow it; if completion
        # wins, the terminal write linearizes before shutdown.
        with self._state_lock:
            if self._shutdown_event.is_set():
                raise _InferenceLeaseLost("inference_worker_shutdown")
            return self.jobs.complete_job(
                self.device_token,
                job.job_id,
                lease_token=lease_token,
                result_text=result_text,
                error_code=error_code,
            )

    def shutdown(self) -> None:
        """Stop future work and signal active inference to discard its output."""
        with self._state_lock:
            self._shutdown_event.set()

    def _generate_with_heartbeat(self, job, provider, deadline):
        """Renew the exact claim during synchronous provider operations."""
        stop = threading.Event()
        lost = threading.Event()

        def renew():
            while not stop.wait(self.heartbeat_interval):
                if self._shutdown_event.is_set():
                    lost.set()
                    return
                try:
                    renewed = self.jobs.renew_job_lease(
                        self.device_token, job.job_id, lease_token=job.lease_token,
                    )
                except Exception:
                    renewed = False
                if renewed is not True:
                    lost.set()
                    return

        if self._shutdown_event.is_set():
            raise _InferenceLeaseLost("inference_worker_shutdown")
        heartbeat = threading.Thread(
            target=renew, name="yuki-inference-lease-heartbeat", daemon=True,
        )
        heartbeat.start()
        response = None
        operation_error = None
        try:
            available = provider.is_available(deadline_monotonic=deadline)
            if self.monotonic_clock() >= deadline:
                raise TimeoutError("inference_deadline_exceeded")
            if lost.is_set() or self._shutdown_event.is_set():
                raise _InferenceLeaseLost("inference_lease_lost")
            if available:
                response = provider.generate_chat(
                    messages=[{"role": "user", "content": job.input_text}],
                    tools=[],
                    tool_choice="none",
                    deadline_monotonic=deadline,
                )
        except Exception as exc:
            operation_error = exc
        finally:
            stop.set()
            heartbeat.join(timeout=max(6.0, self.heartbeat_interval * 2.0))
        if heartbeat.is_alive():
            # A heartbeat that outlives its bounded join is an unsafe worker
            # state. Poison this instance so it cannot claim more jobs while
            # an orphaned renewal call may still be in flight.
            self._shutdown_event.set()
        if heartbeat.is_alive() or lost.is_set() or self._shutdown_event.is_set():
            raise _InferenceLeaseLost("inference_lease_lost")
        if operation_error is not None:
            raise operation_error
        return response

    def run_once(self) -> WorkerRun:
        # Prevent concurrent callers from creating overlapping provider calls
        # or multiple heartbeat threads on one worker instance.
        if not self._run_lock.acquire(blocking=False):
            return WorkerRun(False, None, "busy")
        try:
            return self._run_once()
        finally:
            self._run_lock.release()

    def _run_once(self) -> WorkerRun:
        if self._shutdown_event.is_set():
            return WorkerRun(False, None, "shutdown")
        # Authenticate and authorize the paired device before it can consume work.
        principal = self._principal()
        self.authorization_gateway.require(AuthorizationRequest(
            principal=principal,
            action="inference:claim",
            resource="inference-device:" + principal.principal_id,
            risk="high",
            expected_policy_revision=self.policy_revision,
        ))
        job = self.jobs.claim_next(self.device_token)
        if job is None:
            return WorkerRun(False, None, "idle")
        # Shutdown may race with the claim transaction. Never begin provider
        # work after shutdown has already linearized; leave the fenced claim
        # running so normal lease expiry retires it without automatic replay.
        if self._shutdown_event.is_set():
            return WorkerRun(True, job.job_id, "failed", "inference_worker_shutdown")
        deadline = self.monotonic_clock() + self.execution_timeout
        provider = self.providers.get(job.model_id)
        try:
            if provider is None:
                self._complete(job, error_code="model_not_allowlisted")
                return WorkerRun(True, job.job_id, "failed", "model_not_allowlisted")
            intent = json.dumps({
                "job_id": job.job_id,
                "model_id": job.model_id,
                "input_sha256": hashlib.sha256(job.input_text.encode("utf-8")).hexdigest(),
            }, sort_keys=True, separators=(",", ":")).encode("utf-8")
            resource_digest = hashlib.sha256(intent).hexdigest()
            try:
                self._authorize(
                    action="inference:execute",
                    resource="inference-request:sha256:" + resource_digest,
                    task_id=job.job_id,
                )
            except PermissionError:
                self._complete(job, error_code="inference_not_authorized")
                return WorkerRun(True, job.job_id, "failed", "inference_not_authorized")
            if self.monotonic_clock() >= deadline:
                self._complete(job, error_code="inference_deadline_exceeded")
                return WorkerRun(True, job.job_id, "failed", "inference_deadline_exceeded")
            response = self._generate_with_heartbeat(job, provider, deadline)
            if response is None:
                self._complete(job, error_code="model_unavailable")
                return WorkerRun(True, job.job_id, "failed", "model_unavailable")
            if self.monotonic_clock() >= deadline:
                self._complete(job, error_code="inference_deadline_exceeded")
                return WorkerRun(True, job.job_id, "failed", "inference_deadline_exceeded")
            if not isinstance(response, dict) or not isinstance(response.get("text"), str):
                raise ValueError("invalid_provider_response")
            output = response["text"]
            if len(output.encode("utf-8")) > self.max_output_bytes:
                self._complete(job, error_code="output_too_large")
                return WorkerRun(True, job.job_id, "failed", "output_too_large")
            self._complete(job, result_text=output)
            return WorkerRun(True, job.job_id, "succeeded")
        except _InferenceLeaseLost:
            return WorkerRun(True, job.job_id, "failed", "inference_lease_lost")
        except TimeoutError:
            try:
                self._complete(job, error_code="inference_deadline_exceeded")
            except (LookupError, ValueError, PermissionError):
                pass
            return WorkerRun(True, job.job_id, "failed", "inference_deadline_exceeded")
        except PermissionError:
            # Credential revocation is terminal for this worker process.
            raise
        except Exception:
            # Persist a stable code, never provider exception details or prompts.
            try:
                self._complete(job, error_code="inference_failed")
            except (LookupError, ValueError, PermissionError):
                # A reclaimed, cancelled, expired or revoked claim is no longer ours.
                pass
            return WorkerRun(True, job.job_id, "failed", "inference_failed")


class _InferenceLeaseLost(RuntimeError):
    """The inference worker lost its claim or was shut down during execution."""
