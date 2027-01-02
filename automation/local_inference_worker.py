"""Bounded local Ollama worker for authenticated, lease-fenced inference jobs.

The worker is deliberately host-managed: an application-owned process
invokes run_once for finite work or run_forever for bounded polling. The parent
retains lease authority while a spawned, killable child performs each provider
operation; one bounded lease-heartbeat thread renews the exact claim token.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
import threading
from types import MappingProxyType
import time
from typing import Callable, Mapping, TYPE_CHECKING

from providers.ollama import OllamaProvider
from providers.isolated_ollama import IsolatedOllamaExecutor

if TYPE_CHECKING:
    from core.inference_jobs import InferenceJobService


def _is_finite_number(value) -> bool:
    """Check numeric finiteness without leaking int-to-float overflow."""
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


class _LeaseLost(RuntimeError):
    """The worker can no longer prove ownership of its inference claim."""


class _ProviderOperationError(RuntimeError):
    """A provider failure, kept distinct from host credential revocation."""


@dataclass(frozen=True)
class _ProviderConfig:
    """Immutable host snapshot for a production provider allowlist entry."""

    base_url: str
    model: str
    timeout: float

    def build(self) -> OllamaProvider:
        # Re-validate the copied values at the operation boundary. Never trust
        # mutable provider attributes after the worker has been constructed.
        return OllamaProvider(
            base_url=self.base_url, model=self.model, timeout=self.timeout
        )


@dataclass(frozen=True)
class WorkerRun:
    claimed: bool
    job_id: str | None
    status: str
    error_code: str | None = None

@dataclass(frozen=True)
class WorkerServiceHealth:
    status: str
    cycles: int
    processed_jobs: int
    succeeded_jobs: int
    failed_jobs: int
    consecutive_errors: int
    last_cycle_at: str | None
    last_error_code: str | None
    stopped_reason: str | None


class _CancellationSignal:
    """Read-only combination of worker shutdown and claim-loss signals."""

    def __init__(self, *events):
        self._events = events

    def is_set(self) -> bool:
        return any(event.is_set() for event in self._events)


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
        if (
            not isinstance(device_token, str)
            or re.fullmatch(r"[A-Za-z0-9_-]{20,256}", device_token) is None
        ):
            raise ValueError("invalid_device_credential")
        if not isinstance(providers, Mapping) or not 1 <= len(providers) <= 32:
            raise ValueError("configure_between_1_and_32_model_providers")
        normalized: dict[str, OllamaProvider] = {}
        provider_configs: dict[str, _ProviderConfig] = {}
        for model_id, provider in providers.items():
            if not isinstance(model_id, str) or not model_id.strip() or len(model_id) > 120:
                raise ValueError("invalid_model_allowlist_entry")
            if not isinstance(provider, OllamaProvider):
                raise TypeError("each_provider_must_be_an_OllamaProvider")
            if jobs.lease_seconds <= provider.timeout + 15:
                raise ValueError("job_lease_must_exceed_provider_timeout_by_15_seconds")
            normalized[model_id] = provider
            if type(provider) is OllamaProvider:
                provider_configs[model_id] = _ProviderConfig(
                    base_url=provider.base_url,
                    model=provider.model,
                    timeout=provider.timeout,
                )
        if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= 200_000:
            raise ValueError("invalid_max_output_bytes")
        if not callable(getattr(jobs, "renew_job_lease", None)):
            raise TypeError("jobs_must_provide_authenticated_lease_renewal")
        if heartbeat_interval is None:
            heartbeat_interval = min(10.0, jobs.lease_seconds / 3.0)
        if (isinstance(heartbeat_interval, bool)
                or not isinstance(heartbeat_interval, (int, float))
                or not _is_finite_number(heartbeat_interval)
                or heartbeat_interval <= 0
                or heartbeat_interval >= jobs.lease_seconds / 2.0):
            raise ValueError("heartbeat_interval_must_be_positive_and_below_half_lease")
        self.heartbeat_interval = float(heartbeat_interval)
        self.jobs = jobs
        self.device_token = device_token
        # The model allowlist cannot be extended or replaced after validation.
        # Production provider attributes are separately snapshotted below so a
        # mutable object reference cannot redirect a later child process.
        self.providers = MappingProxyType(dict(normalized))
        self._provider_configs = MappingProxyType(dict(provider_configs))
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
        self._shutdown_event = threading.Event()
        # A storage renewal may block inside a filesystem/SQLite call. Keep
        # ownership of the sole heartbeat thread so repeated worker cycles
        # cannot accumulate abandoned daemon threads.
        self._heartbeat_guard = threading.Lock()
        self._heartbeat_thread = None

    def close(self) -> None:
        """Request graceful stop and cancel any in-flight isolated provider call."""
        self._shutdown_event.set()

    def run_forever(
        self,
        *,
        stop_event=None,
        idle_interval_seconds: float = 1.0,
        error_backoff_initial_seconds: float = 0.5,
        error_backoff_max_seconds: float = 30.0,
        max_consecutive_errors: int = 8,
        wait: Callable[[float], object] | None = None,
    ) -> WorkerServiceHealth:
        """Run bounded polling cycles under an explicitly owned host lifecycle.

        Stop is observed between cycles and during provider execution when
        close() is called. Expired or interrupted claims are never replayed.
        """
        for name, value, low, high in (
            ("idle_interval_seconds", idle_interval_seconds, 0.05, 300.0),
            ("error_backoff_initial_seconds", error_backoff_initial_seconds, 0.05, 60.0),
            ("error_backoff_max_seconds", error_backoff_max_seconds, 0.05, 300.0),
        ):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not _is_finite_number(value) or not low <= value <= high):
                raise ValueError(name + "_out_of_bounds")
        if error_backoff_max_seconds < error_backoff_initial_seconds:
            raise ValueError("error_backoff_max_below_initial")
        if type(max_consecutive_errors) is not int or not 1 <= max_consecutive_errors <= 100:
            raise ValueError("invalid_max_consecutive_errors")
        if stop_event is not None and not callable(getattr(stop_event, "is_set", None)):
            raise TypeError("stop_event_must_provide_is_set")
        if wait is not None and not callable(wait):
            raise TypeError("wait_must_be_callable")

        def stopped():
            return self._shutdown_event.is_set() or (
                stop_event is not None and stop_event.is_set()
            )

        def wait_for_stop(seconds: float) -> None:
            if wait is not None:
                wait(seconds)
                return
            deadline = time.monotonic() + seconds
            while not stopped():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                # Observe both host cancellation and close() without waiting
                # for a potentially long idle/backoff interval to expire.
                self._shutdown_event.wait(min(remaining, 0.25))
                if stop_event is not None and not stopped():
                    stop_wait = getattr(stop_event, "wait", None)
                    if callable(stop_wait):
                        stop_wait(min(remaining, 0.25))

        cycles = processed = succeeded = failed = consecutive = 0
        last_cycle_at = last_error_code = stopped_reason = None
        status = "running"
        while not stopped():
            try:
                result = self.run_once()
                if result.status == "stopped":
                    break
                cycles += 1
                if result.claimed:
                    processed += 1
                    succeeded += result.status == "succeeded"
                    failed += result.status == "failed"
                consecutive = 0
                last_error_code = None
                last_cycle_at = datetime.now(timezone.utc).isoformat()
                status = "running"
                if result.status == "idle":
                    wait_for_stop(float(idle_interval_seconds))
            except PermissionError:
                consecutive += 1
                last_error_code = "authorization_denied"
                status = "degraded"
                stopped_reason = "authorization_failed"
                break
            except Exception:
                consecutive += 1
                last_error_code = "worker_cycle_failed"
                status = "degraded"
                if consecutive >= max_consecutive_errors:
                    stopped_reason = "consecutive_error_limit"
                    break
                delay = min(
                    float(error_backoff_max_seconds),
                    float(error_backoff_initial_seconds) * (2 ** (consecutive - 1)),
                )
                wait_for_stop(delay)
        if stopped_reason is None:
            stopped_reason = "stop_requested"
        return WorkerServiceHealth(
            status="degraded" if status == "degraded" else "stopped",
            cycles=cycles,
            processed_jobs=processed,
            succeeded_jobs=succeeded,
            failed_jobs=failed,
            consecutive_errors=consecutive,
            last_cycle_at=last_cycle_at,
            last_error_code=last_error_code,
            stopped_reason=stopped_reason,
        )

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
        try:
            valid_deadline = (
                not isinstance(deadline_seconds, bool)
                and isinstance(deadline_seconds, (int, float))
                and math.isfinite(deadline_seconds)
                and 0 < deadline_seconds <= 180.0
            )
        except (OverflowError, TypeError, ValueError):
            valid_deadline = False
        if not valid_deadline:
            raise ValueError("invalid_provider_operation_deadline")

        stop = threading.Event()
        lost = threading.Event()
        deadline = time.monotonic() + float(deadline_seconds)

        cancellation = _CancellationSignal(lost, self._shutdown_event)

        def renew():
            while not stop.wait(self.heartbeat_interval):
                if stop.is_set():
                    return
                if self._shutdown_event.is_set():
                    lost.set()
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
        with self._heartbeat_guard:
            previous = self._heartbeat_thread
            if previous is not None and previous.is_alive():
                raise _LeaseLost("previous_lease_heartbeat_still_running")
            self._heartbeat_thread = heartbeat
            heartbeat.start()
        response = None
        provider_error = None
        try:
            response = self.provider_executor.execute(
                provider, operation_name, deadline_seconds=deadline_seconds,
                messages=messages, tools=tools, cancel_event=cancellation,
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
            else:
                with self._heartbeat_guard:
                    if self._heartbeat_thread is heartbeat:
                        self._heartbeat_thread = None

        if lost.is_set() or self._shutdown_event.is_set() or time.monotonic() >= deadline:
            raise _LeaseLost("inference_lease_lost_or_deadline_exceeded")
        if provider_error is not None:
            # Provider implementations may themselves raise PermissionError.
            # That is not evidence that the paired device credential was
            # revoked; only host-owned claim/completion authorization errors
            # should terminate the worker process.
            raise _ProviderOperationError("provider_operation_failed") from provider_error
        return response

    def _provider_for_model(self, model_id: str):
        provider = self.providers.get(model_id)
        if provider is None:
            return None
        config = self._provider_configs.get(model_id)
        return config.build() if config is not None else provider

    def _generate_with_heartbeat(self, job, provider):
        return self._call_with_heartbeat(
            job, provider, "generate_chat",
            messages=[{"role": "user", "content": job.input_text}],
            tools=[],
            deadline_seconds=float(provider.timeout) + 5.0,
        )

    def run_once(self) -> WorkerRun:
        """Claim and execute at most one job concurrently per worker instance."""
        if self._shutdown_event.is_set():
            return WorkerRun(False, None, "stopped")
        if not self._run_lock.acquire(blocking=False):
            return WorkerRun(False, None, "busy")
        try:
            return self._run_once_locked()
        finally:
            self._run_lock.release()

    def _run_once_locked(self) -> WorkerRun:
        if self._shutdown_event.is_set():
            return WorkerRun(False, None, "stopped")
        # A prior storage renewal may still be blocked after its provider
        # operation was abandoned. Do not claim another job until that sole
        # heartbeat has exited; otherwise the new claim has no renewal thread.
        with self._heartbeat_guard:
            previous = self._heartbeat_thread
            if previous is not None and previous.is_alive():
                return WorkerRun(False, None, "busy")
        job = self.jobs.claim_next(self.device_token)
        if job is None:
            return WorkerRun(False, None, "idle")
        provider = self._provider_for_model(job.model_id)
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
