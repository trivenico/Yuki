"""Finite, host-scheduled workspace OAuth refresh batches.

No thread, cron, or queue is started here. The host supplies trusted bindings
and invokes bounded cycles from its scheduler.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import islice
from typing import Any, Callable, Iterable

from core.workspace_oauth_refresh import WorkspaceOAuthRefreshService


@dataclass(frozen=True)
class WorkspaceOAuthRefreshBinding:
    provider_id: str
    account_id: str
    service: WorkspaceOAuthRefreshService


@dataclass(frozen=True)
class WorkspaceOAuthRefreshCycleReport:
    attempted: int
    refreshed: int
    not_due: int
    failed: int
    interrupted: bool


class WorkspaceOAuthRefreshSupervisor:
    """Run bounded, sequential refreshes for one authenticated workspace actor."""

    def __init__(
        self,
        *,
        resolve_bindings: Callable[[Any, str], Iterable[WorkspaceOAuthRefreshBinding]],
        authorize: Callable[[Any, str], bool],
        max_per_provider: int = 5,
    ):
        if not callable(resolve_bindings) or not callable(authorize):
            raise TypeError("trusted binding resolver and workspace authorization are required")
        if type(max_per_provider) is not int or not 1 <= max_per_provider <= 20:
            raise ValueError("max_per_provider must be from 1 to 20")
        self._resolve = resolve_bindings
        self._authorize = authorize
        self._max_per_provider = max_per_provider

    def run_cycle(
        self, *, actor: Any, workspace_id: str, max_accounts: int = 20,
        should_stop: Callable[[], bool] | None = None,
    ) -> WorkspaceOAuthRefreshCycleReport:
        if (not isinstance(workspace_id, str) or not workspace_id
                or len(workspace_id) > 128 or workspace_id != workspace_id.strip()):
            raise ValueError("invalid_workspace_id")
        if type(max_accounts) is not int or not 1 <= max_accounts <= 100:
            raise ValueError("max_accounts must be from 1 to 100")
        if should_stop is not None and not callable(should_stop):
            raise TypeError("should_stop must be callable")
        try:
            if self._authorize(actor, workspace_id) is not True:
                raise PermissionError("workspace refresh denied")
            bindings = tuple(islice(iter(self._resolve(actor, workspace_id)), max_accounts + 1))
        except PermissionError:
            raise
        except Exception:
            raise RuntimeError("workspace refresh configuration unavailable") from None
        if len(bindings) > max_accounts:
            raise ValueError("refresh binding set exceeds cycle limit")
        seen: set[tuple[str, str]] = set()
        provider_counts: dict[str, int] = {}
        attempted = refreshed = not_due = failed = 0
        interrupted = False
        for binding in bindings:
            if not isinstance(binding, WorkspaceOAuthRefreshBinding):
                raise TypeError("refresh resolver returned an invalid binding")
            key = (binding.provider_id, binding.account_id)
            if key in seen:
                raise ValueError("duplicate refresh binding")
            seen.add(key)
            if provider_counts.get(binding.provider_id, 0) >= self._max_per_provider:
                failed += 1
                continue
            if should_stop is not None:
                stop = should_stop()
                if type(stop) is not bool:
                    raise TypeError("should_stop must return bool")
                if stop:
                    interrupted = True
                    break
            provider_counts[binding.provider_id] = provider_counts.get(binding.provider_id, 0) + 1
            attempted += 1
            try:
                result = binding.service.refresh(
                    actor=actor, workspace_id=workspace_id,
                    provider_id=binding.provider_id, account_id=binding.account_id,
                )
                if result.status == "refreshed":
                    refreshed += 1
                elif result.status == "not_due":
                    not_due += 1
                else:
                    failed += 1
            except Exception:
                # Never propagate provider exceptions or token-bearing payloads.
                failed += 1
        return WorkspaceOAuthRefreshCycleReport(
            attempted=attempted, refreshed=refreshed, not_due=not_due,
            failed=failed, interrupted=interrupted,
        )
