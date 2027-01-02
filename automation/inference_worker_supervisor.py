"""Explicit lifecycle supervisor for an authenticated local inference worker.

This module starts no background resources at import time. The host must
construct the worker with trusted credentials/configuration and run this
supervisor inside an explicitly owned service lifecycle.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import math
import threading
from typing import Callable

def _is_finite_number(value) -> bool:
    """Check numeric finiteness without leaking int-to-float overflow."""
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False



@dataclass(frozen=True)
class InferenceSupervisorStats:
    claimed: int
    succeeded: int
    failed: int
    idle_polls: int
    transient_errors: int
    stopped_reason: str


class InferenceWorkerSupervisor:
    """Run one worker serially with bounded polling and retry backoff."""

    def __init__(
        self,
        worker,
        *,
        idle_interval: float = 1.0,
        error_backoff_initial: float = 1.0,
        error_backoff_max: float = 30.0,
        max_consecutive_errors: int = 8,
        stop_event=None,
        wait: Callable[[float], object] | None = None,
        logger=None,
    ):
        if not callable(getattr(worker, "run_once", None)):
            raise TypeError("worker_must_provide_run_once")
        for name, value, low, high in (
            ("idle_interval", idle_interval, 0.05, 60.0),
            ("error_backoff_initial", error_backoff_initial, 0.05, 60.0),
            ("error_backoff_max", error_backoff_max, 0.05, 300.0),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not _is_finite_number(value)
                or not low <= value <= high
            ):
                raise ValueError("invalid_" + name)
        if error_backoff_max < error_backoff_initial:
            raise ValueError("error_backoff_max_must_be_at_least_initial")
        if type(max_consecutive_errors) is not int or not 1 <= max_consecutive_errors <= 100:
            raise ValueError("invalid_max_consecutive_errors")

        self.worker = worker
        self.idle_interval = float(idle_interval)
        self.error_backoff_initial = float(error_backoff_initial)
        self.error_backoff_max = float(error_backoff_max)
        self.max_consecutive_errors = max_consecutive_errors
        self.stop_event = stop_event if stop_event is not None else threading.Event()
        if not callable(getattr(self.stop_event, "is_set", None)):
            raise TypeError("stop_event_must_provide_is_set")
        if wait is None:
            default_wait = getattr(self.stop_event, "wait", None)
            if not callable(default_wait):
                raise TypeError("stop_event_must_provide_wait")
            self._wait = default_wait
        else:
            if not callable(wait):
                raise TypeError("wait_must_be_callable")
            self._wait = wait
        self.logger = logger if logger is not None else logging.getLogger(__name__)

    @staticmethod
    def _validate_result(result):
        """Validate the complete worker outcome before changing counters."""
        claimed = getattr(result, "claimed", None)
        status = getattr(result, "status", None)
        job_id = getattr(result, "job_id", None)
        error_code = getattr(result, "error_code", None)

        if not isinstance(claimed, bool):
            raise TypeError("worker_returned_invalid_claim_state")
        if error_code is not None and (
            not isinstance(error_code, str)
            or not error_code
            or len(error_code) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in error_code)
        ):
            raise TypeError("worker_returned_invalid_error_code")

        if not claimed:
            if status not in {"idle", "busy", "stopped"} or job_id is not None or error_code is not None:
                raise TypeError("worker_returned_invalid_unclaimed_outcome")
            return False, status

        if (
            status not in {"succeeded", "failed", "lease_lost", "cancelled"}
            or not isinstance(job_id, str)
            or not job_id.strip()
            or len(job_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in job_id)
        ):
            raise TypeError("worker_returned_invalid_claimed_outcome")

        # A terminal status and its error metadata must agree. A success cannot
        # carry a failure code; failed and lease-lost claims must explain their
        # terminal failure with a bounded, already-validated code. Cancellation
        # may be initiated by the owner with or without a provider error code.
        if status == "succeeded" and error_code is not None:
            raise TypeError("worker_returned_success_with_error_code")
        if status in {"failed", "lease_lost"} and error_code is None:
            raise TypeError("worker_returned_failure_without_error_code")
        return True, status

    def run_forever(self) -> InferenceSupervisorStats:
        claimed = succeeded = failed = idle = errors = consecutive = 0
        reason = "stop_requested"

        try:
            while not self.stop_event.is_set():
                try:
                    result = self.worker.run_once()
                    has_claim, status = self._validate_result(result)
                    # Only a fully validated result proves the previous iteration
                    # recovered. Malformed outcomes cannot evade the error limit.
                    consecutive = 0
                    if not has_claim:
                        if status == "stopped":
                            reason = "worker_stopped"
                            break
                        idle += 1
                        self._wait(self.idle_interval)
                        continue

                    claimed += 1
                    if status == "succeeded":
                        succeeded += 1
                    else:
                        # lease_lost and cancelled are terminal claim outcomes.
                        # Retrying requires a separate owner-authorized new job.
                        failed += 1
                except PermissionError:
                    reason = "device_authentication_failed"
                    self.logger.warning(
                        "Inference worker stopped because device authentication failed"
                    )
                    break
                except Exception as exc:
                    errors += 1
                    consecutive += 1
                    # Exception text may contain prompts, endpoints, or credentials.
                    self.logger.error(
                        "Inference worker error (%s); consecutive=%d",
                        type(exc).__name__,
                        consecutive,
                    )
                    if consecutive >= self.max_consecutive_errors:
                        reason = "consecutive_error_limit"
                        break
                    exponent = min(consecutive - 1, 16)
                    delay = min(
                        self.error_backoff_max,
                        self.error_backoff_initial * (2 ** exponent),
                    )
                    self._wait(delay)

        finally:
            # The supervisor owns this worker lifecycle. Always request worker
            # shutdown after normal stop, authentication failure, or error-budget
            # exhaustion so isolated provider work is not left running.
            close = getattr(self.worker, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as exc:
                    # Cleanup failures are observable but must not expose exception
                    # text, which may contain provider or credential material.
                    errors += 1
                    self.logger.error(
                        "Inference worker shutdown error (%s)", type(exc).__name__
                    )
                    if reason == "stop_requested":
                        reason = "worker_shutdown_failed"

        return InferenceSupervisorStats(
            claimed, succeeded, failed, idle, errors, reason
        )
