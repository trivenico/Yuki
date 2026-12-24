"""Bounded local Ollama worker for authenticated, lease-fenced inference jobs.

The worker is deliberately pull-based: callers invoke run_once from an
application-managed process. The parent retains lease authority while a
spawned, killable child performs each provider operation; one bounded
lease-heartbeat thread renews the exact claim token.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import threading
import time
from typing import Mapping, TYPE_CHECKING

from providers.ollama import OllamaProvider
from providers.isolated_ollama import IsolatedOllamaExecutor

if TYPE_CHECKING:
    from core.inference_jobs import InferenceJobService


class _LeaseLost(RuntimeError):
    """The worker can no longer prove ownership of its inference claim."""


class _ProviderOperationError(RuntimeError):
    """A provider failure, kept distinct from host credential revocation."""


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
        heartbeat_interval: float | None = None,
        provider_executor=None,
    ):
        if not callable(getattr(jobs, "claim_next", None)) or not callable(
            getattr(jobs, "complete_job", None)
        ):
            raise TypeError("jobs_must_provide_claim_and_completion")
        if type(getattr(jobs, "lease_seconds", None)) is not int:
            raise TypeError("jobs_must_expose_integer_lease_seconds")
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
        if not callable(getattr(jobs, "renew_job_lease", None)):
            raise TypeError("jobs_must_provide_authenticated_lease_renewal")
        if heartbeat_interval is None:
            heartbeat_interval = min(10.0, jobs.lease_seconds / 3.0)
        if (isinstance(heartbeat_interval, bool)
                or not isinstance(heartbeat_interval, (int, float))
                or not math.isfinite(heartbeat_interval)
                or heartbeat_interval <= 0
                or heartbeat_interval >= jobs.lease_seconds / 2.0):
            raise ValueError("heartbeat_interval_must_be_positive_and_below_half_lease")
        self.heartbeat_interval = float(heartbeat_interval)
        self.jobs = jobs
        self.device_token = device_token
        self.providers = normalized
        self.max_output_bytes = max_output_bytes
        if provider_executor is None:
            if any(type(provider) is not OllamaProvider for provider in normalized.values()):
                raise TypeError("production_executor_requires_exact_OllamaProvider")
            provider_executor = IsolatedOllamaExecutor()
        self.provider_executor = provider_executor
        if not callable(getattr(self.provider_executor, "execute", None)):
            raise TypeError("provider_executor_must_expose_execute")
        # A worker instance owns at most one provider operation at a time.
        # Fleet-wide limits remain the supervisor/deployment responsibility.
        self._run_lock = threading.Lock()

    def _complete(self, job, *, result_text=None, error_code=None):
        lease_token = getattr(job, "lease_token", None)
        if not isinstance(lease_token, str) or not 40 <= len(lease_token) <= 64:
            raise PermissionError("missing_current_job_lease")
        return self.jobs.complete_job(
            self.device_token,
            job.job_id,
            lease_token=lease_token,
            result_text=result_text,
            error_code=error_code,
        )

    def _call_with_heartbeat(
        self, job, provider, operation_name, *, deadline_seconds: float,
        messages=None, tools=None,
    ):
        """Run one provider operation while renewing the exact claim.

        Both provider readiness probes and generation can block on network or
        model startup. They share the same fenced heartbeat lifecycle so neither
        phase can silently outlive the job lease.
        """
        lease_token = getattr(job, "lease_token", None)
        if not isinstance(lease_token, str) or not 40 <= len(lease_token) <= 64:
            raise PermissionError("missing_current_job_lease")
        if operation_name not in {"is_available", "generate_chat"}:
            raise ValueError("unsupported_provider_operation")
        if (isinstance(deadline_seconds, bool)
                or not isinstance(deadline_seconds, (int, float))
                or not math.isfinite(deadline_seconds)
                or deadline_seconds <= 0):
            raise ValueError("invalid_provider_operation_deadline")

        stop = threading.Event()
        lost = threading.Event()
        deadline = time.monotonic() + float(deadline_seconds)

        def renew():
            while not stop.wait(self.heartbeat_interval):
                if stop.is_set():
                    return
                if time.monotonic() >= deadline:
                    lost.set()
                    return
                try:
                    renewed = self.jobs.renew_job_lease(
                        self.device_token, job.job_id, lease_token=lease_token,
                        deadline_monotonic=deadline,
                    )
                    if (
                        getattr(renewed, "job_id", None) != job.job_id
                        or getattr(renewed, "lease_token", None) != lease_token
                    ):
                        lost.set()
                        return
                except Exception:
                    lost.set()
                    return

        heartbeat = threading.Thread(
            target=renew,
            name="yuki-inference-lease-heartbeat",
            daemon=True,
        )
        heartbeat.start()
        response = None
        provider_error = None
        try:
            response = self.provider_executor.execute(
                provider, operation_name, deadline_seconds=deadline_seconds,
                messages=messages, tools=tools, cancel_event=lost,
            )
        except Exception as exc:
            provider_error = exc
        finally:
            # Never wait on a lock held across the storage renewal call: a
            # blocked database/filesystem operation must not make shutdown
            # itself unbounded. An in-flight renewal is fenced by the exact
            # claim token; its late completion cannot publish provider output.
            stop.set()
            heartbeat.join(timeout=max(1.0, self.heartbeat_interval * 2.0))
            if heartbeat.is_alive():
                lost.set()

        if lost.is_set() or time.monotonic() >= deadline:
            raise _LeaseLost("inference_lease_lost_or_deadline_exceeded")
        if provider_error is not None:
            # Provider implementations may themselves raise PermissionError.
            # That is not evidence that the paired device credential was
            # revoked; only host-owned claim/completion authorization errors
            # should terminate the worker process.
            raise _ProviderOperationError("provider_operation_failed") from provider_error
        return response

    def _generate_with_heartbeat(self, job, provider):
        return self._call_with_heartbeat(
            job, provider, "generate_chat",
            messages=[{"role": "user", "content": job.input_text}],
            tools=[],
            deadline_seconds=float(provider.timeout) + 5.0,
        )

    def run_once(self) -> WorkerRun:
        """Claim and execute at most one job concurrently per worker instance."""
        if not self._run_lock.acquire(blocking=False):
            return WorkerRun(False, None, "busy")
        try:
            return self._run_once_locked()
        finally:
            self._run_lock.release()

    def _run_once_locked(self) -> WorkerRun:
        job = self.jobs.claim_next(self.device_token)
        if job is None:
            return WorkerRun(False, None, "idle")
        provider = self.providers.get(job.model_id)
        if provider is None:
            self._complete(job, error_code="model_not_allowlisted")
            return WorkerRun(True, job.job_id, "failed", "model_not_allowlisted")
        try:
            available = self._call_with_heartbeat(
                job, provider, "is_available",
                deadline_seconds=float(provider.timeout) + 5.0,
            )
            if available is not True:
                self._complete(job, error_code="model_unavailable")
                return WorkerRun(True, job.job_id, "failed", "model_unavailable")
            response = self._generate_with_heartbeat(job, provider)
            if not isinstance(response, dict) or not isinstance(response.get("text"), str):
                raise ValueError("invalid_provider_response")
            output = response["text"]
            if len(output.encode("utf-8")) > self.max_output_bytes:
                self._complete(job, error_code="output_too_large")
                return WorkerRun(True, job.job_id, "failed", "output_too_large")
            self._complete(job, result_text=output)
            return WorkerRun(True, job.job_id, "succeeded")
        except PermissionError:
            # Credential revocation is terminal for this worker process.
            raise
        except _LeaseLost:
            # Do not publish a result after renewal failed or the hard deadline
            # elapsed. The lease expires naturally and is never auto-replayed.
            return WorkerRun(True, job.job_id, "lease_lost", "lease_renewal_failed")
        except Exception:
            # Persist a stable code, never provider exception details or prompts.
            try:
                self._complete(job, error_code="inference_failed")
            except (LookupError, ValueError, PermissionError):
                # A reclaimed, cancelled, expired or revoked claim is no longer ours.
                pass
            # Report the durable job state rather than claiming failure when an
            # owner cancellation won the race with provider completion.
            try:
                current = self.jobs.get_job(job.owner_id, job.job_id)
            except Exception:
                current = None
            if current is not None and current.status in {
                "succeeded", "failed", "cancelled"
            }:
                return WorkerRun(
                    True, job.job_id, current.status, current.error_code
                )
            return WorkerRun(True, job.job_id, "failed", "inference_failed")
