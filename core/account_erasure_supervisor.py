"""Finite-cycle host supervision for owner-scoped account erasure.

This is an explicitly invoked scheduler unit, not a daemon. It processes at
most one stage per request in a bounded cycle and never steals running leases.
User-scoped callers may use run_cycle; a trusted deployment scheduler uses
run_service_cycle so work can continue after the user's sessions are revoked.
"""
from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Callable

from core.account_erasure_coordinator import AccountErasureCoordinator
from core.account_erasure_ledger import AccountErasureLedger
from core.account_erasure_worker import AccountErasureWorker


@dataclass(frozen=True)
class AccountErasureCycleReport:
    request_ids: tuple[str, ...]
    dispatched_count: int
    completed_count: int
    failed_count: int
    blocked_count: int
    waiting_count: int
    idle: bool


class AccountErasureSupervisor:
    """Run one bounded stage-dispatch pass for the currently authenticated owner."""

    def __init__(
        self,
        ledger: AccountErasureLedger,
        coordinator_for_owner: Callable[[str], AccountErasureCoordinator],
        owner_id_provider: Callable[[], str | None],
        *,
        request_limit: int = 20,
        retry_failed_requests: bool = False,
    ) -> None:
        if not isinstance(ledger, AccountErasureLedger):
            raise TypeError("ledger_must_be_account_erasure_ledger")
        if not callable(coordinator_for_owner):
            raise TypeError("trusted_coordinator_factory_required")
        if not callable(owner_id_provider):
            raise TypeError("authenticated_owner_provider_required")
        if type(request_limit) is not int or not 1 <= request_limit <= 100:
            raise ValueError("request_limit_must_be_between_1_and_100")
        self.ledger = ledger
        self.coordinator_for_owner = coordinator_for_owner
        self.owner_id_provider = owner_id_provider
        if type(retry_failed_requests) is not bool:
            raise ValueError("retry_failed_requests_must_be_boolean")
        self.request_limit = request_limit
        self.retry_failed_requests = retry_failed_requests
        self._cycle_lock = Lock()
        self._closed = False

    def run_cycle(self) -> AccountErasureCycleReport:
        """Process at most request_limit requests, one stage per request."""
        if not self._cycle_lock.acquire(blocking=False):
            raise RuntimeError("account_erasure_cycle_already_running")
        try:
            if self._closed:
                raise RuntimeError("account_erasure_supervisor_closed")
            try:
                owner_id = self.owner_id_provider()
            except Exception:
                raise RuntimeError("authenticated_owner_provider_unavailable") from None
            if owner_id is None:
                return AccountErasureCycleReport((), 0, 0, 0, 0, 0, True)
            if (not isinstance(owner_id, str) or not owner_id.strip()
                    or len(owner_id) > 200 or "\x00" in owner_id):
                raise ValueError("authenticated_owner_identity_invalid")

            try:
                requests = self.ledger.list_owner_requests(
                    owner_id=owner_id, limit=self.request_limit,
                )
            except Exception:
                raise RuntimeError("erasure_request_listing_unavailable") from None
            if not isinstance(requests, list) or len(requests) > self.request_limit:
                raise RuntimeError("erasure_request_batch_invalid")

            # Validate the complete bounded batch before dispatching any
            # irreversible stage. A malformed later row must not allow earlier
            # rows to be processed before the scheduler discovers bad input.
            validated_requests: list[tuple[str, str]] = []
            seen_request_ids: set[str] = set()
            allowed_statuses = {
                "accepted", "pending", "in_progress", "partially_blocked",
                "failed", "completed",
            }
            for request in requests:
                if not isinstance(request, dict):
                    raise RuntimeError("erasure_request_summary_invalid")
                request_id = request.get("request_id")
                status = request.get("status")
                if (not isinstance(request_id, str) or not request_id.strip()
                        or len(request_id) > 100 or "\x00" in request_id):
                    raise RuntimeError("erasure_request_summary_invalid")
                if request_id in seen_request_ids:
                    raise RuntimeError("erasure_request_batch_duplicate_request")
                if not isinstance(status, str) or status not in allowed_statuses:
                    raise RuntimeError("erasure_request_status_invalid")
                seen_request_ids.add(request_id)
                validated_requests.append((request_id, status))

            request_ids: list[str] = []
            dispatched = completed = failed = blocked = waiting = 0
            for request_id, status in validated_requests:
                request_ids.append(request_id)
                if status == "completed":
                    completed += 1
                    continue
                if status == "failed" and not self.retry_failed_requests:
                    failed += 1
                    continue
                try:
                    coordinator = self.coordinator_for_owner(owner_id)
                except Exception:
                    raise RuntimeError("owner_erasure_coordinator_unavailable") from None
                if (not isinstance(coordinator, AccountErasureCoordinator)
                        or coordinator.ledger is not self.ledger):
                    raise TypeError("trusted_owner_scoped_coordinator_required")
                try:
                    result = AccountErasureWorker(coordinator).run_once(
                        owner_id=owner_id, request_id=request_id,
                    )
                except Exception:
                    # Keep provider/adapter exception details and traceback
                    # context out of scheduler-facing errors. The stage ledger
                    # remains authoritative for any persisted attempt outcome.
                    raise RuntimeError("owner_erasure_stage_dispatch_unavailable") from None
                if not isinstance(result, dict):
                    raise RuntimeError("erasure_worker_result_invalid")
                if result.get("dispatched") is True:
                    dispatched += 1
                stage_status = result.get("status")
                if stage_status == "completed":
                    # The worker dispatches only one stage; request completion
                    # is counted only when the ledger summary says completed
                    # on a subsequent cycle.
                    pass
                elif stage_status == "failed":
                    failed += 1
                elif stage_status == "blocked":
                    blocked += 1
                elif stage_status in {
                    "awaiting_worker_recovery", "awaiting_reclaimed_worker_fence",
                    "draining",
                }:
                    waiting += 1
                elif stage_status not in {"pending", "failed", "in_progress"}:
                    # Do not hide unexpected adapter states behind a successful
                    # cycle report. The caller's scheduler should surface failure.
                    raise RuntimeError("erasure_worker_status_unrecognized")
            return AccountErasureCycleReport(
                tuple(request_ids), dispatched, completed, failed, blocked, waiting,
                not (dispatched or failed or blocked or waiting),
            )
        finally:
            self._cycle_lock.release()


    def run_service_cycle(self) -> AccountErasureCycleReport:
        """Dispatch eligible requests using trusted service identity, not user sessions.

        The supervisor's construction and invocation are deployment-internal.
        Owner IDs come only from the private ledger query; no HTTP caller can
        choose an owner or worker. Each request still gets one ordered stage.
        """
        if not self._cycle_lock.acquire(blocking=False):
            raise RuntimeError("account_erasure_cycle_already_running")
        try:
            if self._closed:
                raise RuntimeError("account_erasure_supervisor_closed")
            try:
                requests = self.ledger.list_dispatchable_requests(
                    limit=self.request_limit,
                    include_failed=self.retry_failed_requests,
                )
            except Exception:
                raise RuntimeError("erasure_service_queue_unavailable") from None
            if not isinstance(requests, list) or len(requests) > self.request_limit:
                raise RuntimeError("erasure_service_queue_invalid")

            validated: list[tuple[str, str, str, str]] = []
            seen: set[str] = set()
            for item in requests:
                if not isinstance(item, dict):
                    raise RuntimeError("erasure_service_queue_invalid")
                owner_id = item.get("owner_id")
                request_id = item.get("request_id")
                request_status = item.get("request_status")
                stage_name = item.get("stage_name")
                stage_status = item.get("stage_status")
                if (not isinstance(owner_id, str) or not owner_id.strip()
                        or len(owner_id) > 200 or "\x00" in owner_id
                        or not isinstance(request_id, str) or not request_id.strip()
                        or len(request_id) > 100 or "\x00" in request_id
                        or request_id in seen
                        or not isinstance(request_status, str)
                        or request_status not in {"accepted", "in_progress",
                                                   "partially_blocked", "failed"}
                        or not isinstance(stage_name, str)
                        or stage_name not in {
                            "session_revocation", "active_work_fence", "conversations",
                            "memory", "learning", "knowledge", "credentials",
                            "device_credentials", "encryption_keys", "exports",
                            "logs_and_audit", "backups_and_replicas", "final_verification",
                        }
                        or not isinstance(stage_status, str)
                        or stage_status not in {"pending", "failed"}):
                    raise RuntimeError("erasure_service_queue_invalid")
                if request_status == "failed" and not self.retry_failed_requests:
                    raise RuntimeError("erasure_service_queue_policy_violation")
                seen.add(request_id)
                validated.append((owner_id, request_id, request_status, stage_name))

            request_ids: list[str] = []
            dispatched = completed = failed = blocked = waiting = 0
            for owner_id, request_id, _request_status, expected_stage in validated:
                request_ids.append(request_id)
                try:
                    coordinator = self.coordinator_for_owner(owner_id)
                except Exception:
                    raise RuntimeError("owner_erasure_coordinator_unavailable") from None
                if (not isinstance(coordinator, AccountErasureCoordinator)
                        or coordinator.ledger is not self.ledger):
                    raise TypeError("trusted_owner_scoped_coordinator_required")
                try:
                    result = AccountErasureWorker(coordinator).run_once(
                        owner_id=owner_id, request_id=request_id,
                    )
                except Exception:
                    raise RuntimeError("owner_erasure_stage_dispatch_unavailable") from None
                if (not isinstance(result, dict)
                        or result.get("stage_name") != expected_stage):
                    raise RuntimeError("erasure_worker_result_invalid")
                if result.get("dispatched") is True:
                    dispatched += 1
                stage_status = result.get("status")
                if stage_status == "completed":
                    completed += 1
                elif stage_status == "failed":
                    failed += 1
                elif stage_status == "blocked":
                    blocked += 1
                elif stage_status in {
                    "awaiting_worker_recovery", "awaiting_reclaimed_worker_fence",
                    "draining",
                }:
                    waiting += 1
                elif stage_status not in {"pending", "in_progress"}:
                    raise RuntimeError("erasure_worker_status_unrecognized")
            return AccountErasureCycleReport(
                tuple(request_ids), dispatched, completed, failed, blocked, waiting,
                not (dispatched or failed or blocked or waiting),
            )
        finally:
            self._cycle_lock.release()

    def close(self) -> None:
        """Stop future cycles and drain the currently executing finite cycle."""
        with self._cycle_lock:
            self._closed = True
