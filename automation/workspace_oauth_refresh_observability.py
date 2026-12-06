"""Safe, workspace-scoped OAuth refresh health snapshots."""
from __future__ import annotations

from dataclasses import dataclass
import sqlite3
from typing import Any

from automation.workspace_oauth_refresh_ledger import WorkspaceOAuthRefreshLedger
from automation.provider_rate_limit_ledger import ProviderRateLimitLedger


@dataclass(frozen=True)
class WorkspaceOAuthRefreshHealth:
    scheduled: int
    due: int
    active_cycles: int
    stale_cycles: int
    completed_24h: int
    failed_24h: int
    quota_limited_providers: int


class WorkspaceOAuthRefreshObservability:
    """Expose aggregate health only; never return account IDs or credentials."""

    def __init__(
        self,
        *,
        refresh_ledger: WorkspaceOAuthRefreshLedger,
        rate_limiter: ProviderRateLimitLedger | None = None,
    ) -> None:
        if not isinstance(refresh_ledger, WorkspaceOAuthRefreshLedger):
            raise TypeError("refresh ledger is required")
        if rate_limiter is not None and not isinstance(rate_limiter, ProviderRateLimitLedger):
            raise TypeError("invalid provider rate limiter")
        self._ledger = refresh_ledger
        self._rate_limiter = rate_limiter

    def workspace_health(
        self, *, actor: Any, workspace_id: str,
    ) -> WorkspaceOAuthRefreshHealth:
        self._ledger._allowed(actor, workspace_id, "integrations:read")
        now = int(self._ledger._clock())
        db = sqlite3.connect(self._ledger.database_path, timeout=5.0)
        try:
            schedule = db.execute(
                """SELECT COUNT(*),
                   SUM(CASE WHEN next_run_at<=? THEN 1 ELSE 0 END)
                   FROM workspace_oauth_refresh_schedule WHERE workspace_id=?""",
                (now, workspace_id),
            ).fetchone()
            cycles = db.execute(
                """SELECT
                   SUM(CASE WHEN status='active' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN status='stale' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN status IN ('completed','resolved') AND finished_at>=? THEN 1 ELSE 0 END),
                   SUM(CASE WHEN status='completed' AND outcome_category NOT IN ('none','not_due') AND finished_at>=? THEN 1 ELSE 0 END)
                   FROM workspace_oauth_refresh_cycles WHERE workspace_id=?""",
                (now - 86400, now - 86400, workspace_id),
            ).fetchone()
            scheduled, due = schedule
            active, stale, completed, failed = cycles
            return WorkspaceOAuthRefreshHealth(
                scheduled=int(scheduled or 0), due=int(due or 0),
                active_cycles=int(active or 0), stale_cycles=int(stale or 0),
                completed_24h=int(completed or 0), failed_24h=int(failed or 0),
                quota_limited_providers=0,
            )
        finally:
            db.close()
