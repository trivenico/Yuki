"""Ledger-backed, finite workspace OAuth refresh cycle execution.

The host invokes run_cycle from its managed scheduler. This module starts no
threads or background workers and never persists credentials or provider data.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from automation.workspace_oauth_refresh_ledger import WorkspaceOAuthRefreshLedger
from automation.workspace_oauth_refresh_supervisor import WorkspaceOAuthRefreshBinding
from core.workspace_oauth_refresh import WorkspaceOAuthRefreshError
from automation.provider_rate_limit_ledger import ProviderRateLimitLedger


@dataclass(frozen=True)
class WorkspaceOAuthRefreshRunReport:
    due: int
    attempted: int
    refreshed: int
    not_due: int
    retry_scheduled: int
    reauthorization_required: int
    interrupted: bool


class WorkspaceOAuthRefreshCycleRunner:
    """Execute due bindings with durable reservation and conservative outcomes."""

    def __init__(
        self,
        *,
        ledger: WorkspaceOAuthRefreshLedger,
        resolve_binding: Callable[[Any, str, str, str], WorkspaceOAuthRefreshBinding],
        authorize: Callable[[Any, str], bool],
        next_run_at: Callable[[str, int], int],
        clock: Callable[[], float],
        provider_rate_limiter: ProviderRateLimitLedger | None = None,
    ) -> None:
        if not isinstance(ledger, WorkspaceOAuthRefreshLedger):
            raise TypeError("durable refresh ledger is required")
        if not all(callable(item) for item in (resolve_binding, authorize, next_run_at, clock)):
            raise TypeError("trusted resolver, authorizer, schedule policy and clock are required")
        self._ledger = ledger
        self._resolve = resolve_binding
        self._authorize = authorize
        self._next_run_at = next_run_at
        if provider_rate_limiter is not None and not isinstance(provider_rate_limiter, ProviderRateLimitLedger):
            raise TypeError("provider rate limiter must be a trusted ProviderRateLimitLedger")
        self._rate_limiter = provider_rate_limiter
        self._clock = clock

    def run_cycle(
        self, *, actor: Any, workspace_id: str, limit: int = 20,
        should_stop: Callable[[], bool] | None = None,
    ) -> WorkspaceOAuthRefreshRunReport:
        if self._authorize(actor, workspace_id) is not True:
            raise PermissionError("workspace OAuth refresh denied")
        if should_stop is not None and not callable(should_stop):
            raise TypeError("should_stop must be callable")
        due = self._ledger.due(actor=actor, workspace_id=workspace_id, limit=limit)
        attempted = refreshed = not_due = retry_scheduled = reauth = 0
        interrupted = False
        for provider_id, account_id, _scheduled_at in due:
            if should_stop is not None:
                stop = should_stop()
                if type(stop) is not bool:
                    raise TypeError("should_stop must return bool")
                if stop:
                    interrupted = True
                    break
            cycle_id = self._ledger.start(
                actor=actor, workspace_id=workspace_id,
                provider_id=provider_id, account_id=account_id,
            )
            attempted += 1
            try:
                binding = self._resolve(actor, workspace_id, provider_id, account_id)
                if (not isinstance(binding, WorkspaceOAuthRefreshBinding)
                        or binding.provider_id != provider_id
                        or binding.account_id != account_id):
                    raise RuntimeError("trusted refresh binding mismatch")
                if self._rate_limiter is not None:
                    quota = self._rate_limiter.acquire(provider_id)
                    if not quota.allowed:
                        outcome = "transient_pre_exchange"
                        retry_scheduled += 1
                        result = None
                    else:
                        result = "execute"
                else:
                    result = "execute"
                if result == "execute":
                    if not self._ledger.heartbeat(
                        actor=actor, workspace_id=workspace_id, cycle_id=cycle_id,
                    ):
                        raise RuntimeError("refresh cycle fencing lost")
                    result = binding.service.refresh(
                        actor=actor, workspace_id=workspace_id,
                        provider_id=provider_id, account_id=account_id,
                    )
                if result is None:
                    pass
                elif result.status == "refreshed":
                    outcome = "none"
                    refreshed += 1
                elif result.status == "not_due":
                    outcome = "not_due"
                    not_due += 1
                else:
                    # Unknown result states are treated as ambiguous, never retried.
                    outcome = "uncertain"
                    reauth += 1
            except WorkspaceOAuthRefreshError as exc:
                code = str(exc)
                if code == "refresh_not_started":
                    outcome = "transient_pre_exchange"
                    retry_scheduled += 1
                elif code == "reauthorization_required":
                    outcome = "permanent"
                    reauth += 1
                else:
                    outcome = "uncertain"
                    reauth += 1
            except Exception:
                # Resolver failures before exchange may be transient, but the runner
                # cannot prove that an arbitrary exception happened pre-exchange.
                outcome = "uncertain"
                reauth += 1
            if not self._ledger.heartbeat(
                actor=actor, workspace_id=workspace_id, cycle_id=cycle_id,
            ):
                # A stale-cycle operator must verify the old host process stopped.
                # Never overwrite a stale/resolved cycle from this worker.
                interrupted = True
                break
            now = int(self._clock())
            next_at = self._next_run_at(outcome, now)
            if type(next_at) is not int or next_at < now:
                raise ValueError("schedule policy returned an invalid timestamp")
            self._ledger.finish(
                actor=actor, workspace_id=workspace_id, cycle_id=cycle_id,
                outcome_category=outcome, next_run_at=next_at,
            )
        return WorkspaceOAuthRefreshRunReport(
            due=len(due), attempted=attempted, refreshed=refreshed,
            not_due=not_due, retry_scheduled=retry_scheduled,
            reauthorization_required=reauth, interrupted=interrupted,
        )
