"""Durable workspace-scoped OAuth refresh scheduling and cycle fencing."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import re
import sqlite3
import uuid
from typing import Any, Callable

from core.sqlite_file_security import prepare_private_sqlite_path

_WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")
_PROVIDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")
_ACCOUNT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")
_CATEGORIES = {"none", "not_due", "transient_pre_exchange", "uncertain", "permanent", "interrupted"}


class WorkspaceOAuthRefreshLedgerError(RuntimeError):
    pass


class WorkspaceOAuthRefreshDenied(PermissionError):
    pass


class WorkspaceOAuthRefreshAlreadyActive(WorkspaceOAuthRefreshLedgerError):
    pass


class WorkspaceOAuthRefreshLedger:
    """Persist schedule and one active fenced cycle per workspace/provider/account.

    The ledger stores identifiers, timestamps, counts and outcome categories only.
    It never stores tokens, provider responses, URLs, or exception messages.
    """

    def __init__(self, database_path: str, *, authorize: Callable,
                 clock: Callable[[], float],
                 reauthorization_check: Callable[[Any, str, str, str], bool] | None = None):
        if not callable(authorize) or not callable(clock):
            raise TypeError("trusted authorization and clock callbacks are required")
        if reauthorization_check is not None and not callable(reauthorization_check):
            raise TypeError("reauthorization_check must be callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        self._clock = clock
        self._reauthorization_check = reauthorization_check
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_refresh_schedule (
                workspace_id TEXT NOT NULL, provider_id TEXT NOT NULL, account_id TEXT NOT NULL,
                next_run_at INTEGER NOT NULL, consecutive_failures INTEGER NOT NULL DEFAULT 0,
                last_status TEXT NOT NULL DEFAULT 'never', updated_at INTEGER NOT NULL,
                PRIMARY KEY(workspace_id,provider_id,account_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_refresh_cycles (
                cycle_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, provider_id TEXT NOT NULL,
                account_id TEXT NOT NULL, status TEXT NOT NULL, started_at INTEGER NOT NULL,
                heartbeat_at INTEGER NOT NULL, finished_at INTEGER,
                outcome_category TEXT NOT NULL DEFAULT 'none'
            )""")
            schema = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='workspace_oauth_refresh_cycles'").fetchone()[0]
            if 'UNIQUE(workspace_id,provider_id,account_id,status)' in schema:
                db.execute("ALTER TABLE workspace_oauth_refresh_cycles RENAME TO workspace_oauth_refresh_cycles_legacy")
                db.execute("""CREATE TABLE workspace_oauth_refresh_cycles (
                    cycle_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, provider_id TEXT NOT NULL,
                    account_id TEXT NOT NULL, status TEXT NOT NULL, started_at INTEGER NOT NULL,
                    heartbeat_at INTEGER NOT NULL, finished_at INTEGER,
                    outcome_category TEXT NOT NULL DEFAULT 'none'
                )""")
                db.execute("""INSERT INTO workspace_oauth_refresh_cycles
                    SELECT cycle_id,workspace_id,provider_id,account_id,status,started_at,
                    heartbeat_at,finished_at,outcome_category FROM workspace_oauth_refresh_cycles_legacy""")
                db.execute("DROP TABLE workspace_oauth_refresh_cycles_legacy")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_workspace_oauth_refresh_active
                ON workspace_oauth_refresh_cycles(workspace_id,provider_id,account_id)
                WHERE status IN ('active','stale')""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_workspace_oauth_refresh_due
                ON workspace_oauth_refresh_schedule(next_run_at,workspace_id)""")
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_refresh_audit (
                event_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, actor_id TEXT NOT NULL,
                action TEXT NOT NULL, provider_id TEXT NOT NULL, account_id TEXT NOT NULL,
                cycle_id TEXT, created_at INTEGER NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_workspace_oauth_refresh_audit
                ON workspace_oauth_refresh_audit(workspace_id,created_at DESC,event_id DESC)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS workspace_oauth_refresh_audit_no_update
                BEFORE UPDATE ON workspace_oauth_refresh_audit BEGIN
                SELECT RAISE(ABORT,'refresh audit is append-only'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS workspace_oauth_refresh_audit_no_delete
                BEFORE DELETE ON workspace_oauth_refresh_audit BEGIN
                SELECT RAISE(ABORT,'refresh audit is append-only'); END""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
        finally:
            db.close()

    def _allowed(self, actor: Any, workspace_id: str, action: str) -> None:
        if not isinstance(workspace_id, str) or not _WORKSPACE.fullmatch(workspace_id):
            raise ValueError("invalid_workspace_id")
        try:
            allowed = self._authorize(actor, action, workspace_id) is True
        except Exception:
            allowed = False
        if not allowed:
            raise WorkspaceOAuthRefreshDenied("workspace OAuth refresh action denied")

    @staticmethod
    def _provider_account(provider_id: str, account_id: str) -> tuple[str, str]:
        if not isinstance(provider_id, str) or not _PROVIDER.fullmatch(provider_id):
            raise ValueError("invalid_provider_id")
        if not isinstance(account_id, str) or not _ACCOUNT.fullmatch(account_id):
            raise ValueError("invalid_account_id")
        return provider_id, account_id

    def configure(self, *, actor: Any, workspace_id: str, provider_id: str,
                  account_id: str, next_run_at: int) -> None:
        self._allowed(actor, workspace_id, "integrations:manage")
        provider, account = self._provider_account(provider_id, account_id)
        if type(next_run_at) is not int or next_run_at < 0:
            raise ValueError("invalid_next_run_at")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO workspace_oauth_refresh_schedule
                (workspace_id,provider_id,account_id,next_run_at,updated_at)
                VALUES(?,?,?,?,?) ON CONFLICT(workspace_id,provider_id,account_id)
                DO UPDATE SET next_run_at=excluded.next_run_at,updated_at=excluded.updated_at""",
                (workspace_id, provider, account, next_run_at, now))
            db.execute("COMMIT")

    def get_schedule(self, *, actor: Any, workspace_id: str,
                     provider_id: str, account_id: str) -> dict[str, Any] | None:
        self._allowed(actor, workspace_id, "integrations:read")
        provider, account = self._provider_account(provider_id, account_id)
        with self._connect() as db:
            row = db.execute("""SELECT next_run_at,consecutive_failures,last_status,updated_at
                FROM workspace_oauth_refresh_schedule
                WHERE workspace_id=? AND provider_id=? AND account_id=?""",
                (workspace_id, provider, account)).fetchone()
        if row is None:
            return None
        return {"next_run_at": row[0], "consecutive_failures": row[1],
                "last_status": row[2], "updated_at": row[3]}

    def due(self, *, actor: Any, workspace_id: str, limit: int = 20) -> tuple[tuple[str, str, int], ...]:
        self._allowed(actor, workspace_id, "integrations:read")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        with self._connect() as db:
            rows = db.execute("""SELECT provider_id,account_id,next_run_at
                FROM workspace_oauth_refresh_schedule
                WHERE workspace_id=? AND next_run_at<=?
                  AND NOT EXISTS (
                    SELECT 1 FROM workspace_oauth_refresh_cycles c
                    WHERE c.workspace_id=workspace_oauth_refresh_schedule.workspace_id
                      AND c.provider_id=workspace_oauth_refresh_schedule.provider_id
                      AND c.account_id=workspace_oauth_refresh_schedule.account_id
                      AND c.status IN ('active','stale')
                  )
                ORDER BY next_run_at,provider_id,account_id LIMIT ?""",
                (workspace_id, int(self._clock()), limit)).fetchall()
        return tuple((row[0], row[1], row[2]) for row in rows)

    def start(self, *, actor: Any, workspace_id: str,
              provider_id: str, account_id: str) -> str:
        self._allowed(actor, workspace_id, "integrations:manage")
        provider, account = self._provider_account(provider_id, account_id)
        now = int(self._clock())
        cycle_id = uuid.uuid4().hex
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                schedule = db.execute("""SELECT next_run_at FROM workspace_oauth_refresh_schedule
                    WHERE workspace_id=? AND provider_id=? AND account_id=?""",
                    (workspace_id, provider, account)).fetchone()
                if schedule is None or schedule[0] > now:
                    raise WorkspaceOAuthRefreshLedgerError("refresh is not due")
                db.execute("""INSERT INTO workspace_oauth_refresh_cycles
                    (cycle_id,workspace_id,provider_id,account_id,status,started_at,heartbeat_at)
                    VALUES(?,?,?,?, 'active',?,?)""",
                    (cycle_id, workspace_id, provider, account, now, now))
                db.execute("COMMIT")
            return cycle_id
        except sqlite3.IntegrityError:
            raise WorkspaceOAuthRefreshAlreadyActive("refresh cycle already active") from None
        except Exception:
            raise

    def heartbeat(self, *, actor: Any, workspace_id: str, cycle_id: str) -> bool:
        self._allowed(actor, workspace_id, "integrations:manage")
        if not isinstance(cycle_id, str) or not re.fullmatch(r"[0-9a-f]{32}", cycle_id):
            raise ValueError("invalid_cycle_id")
        with self._connect() as db:
            cursor = db.execute("""UPDATE workspace_oauth_refresh_cycles SET heartbeat_at=?
                WHERE cycle_id=? AND workspace_id=? AND status='active'""",
                (int(self._clock()), cycle_id, workspace_id))
            return cursor.rowcount == 1

    def finish(self, *, actor: Any, workspace_id: str, cycle_id: str,
               outcome_category: str, next_run_at: int) -> None:
        self._allowed(actor, workspace_id, "integrations:manage")
        if outcome_category not in _CATEGORIES:
            raise ValueError("invalid_outcome_category")
        if type(next_run_at) is not int or next_run_at < 0:
            raise ValueError("invalid_next_run_at")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT provider_id,account_id FROM workspace_oauth_refresh_cycles
                WHERE cycle_id=? AND workspace_id=? AND status='active'""",
                (cycle_id, workspace_id)).fetchone()
            if row is None:
                raise WorkspaceOAuthRefreshLedgerError("active refresh cycle not found")
            db.execute("""UPDATE workspace_oauth_refresh_cycles
                SET status='completed',finished_at=?,outcome_category=?
                WHERE cycle_id=? AND workspace_id=? AND status='active'""",
                (now, outcome_category, cycle_id, workspace_id))
            if outcome_category in {"uncertain", "permanent", "interrupted"}:
                # Never automatically retry an ambiguous token exchange. Operator
                # resolution or a fresh authorization must explicitly reschedule it.
                next_run_at = 9223372036854775807
            failures = 0 if outcome_category in {"none", "not_due"} else 1
            db.execute("""UPDATE workspace_oauth_refresh_schedule SET next_run_at=?,
                consecutive_failures=CASE WHEN ?=0 THEN 0 ELSE consecutive_failures+1 END,
                last_status=?,updated_at=?
                WHERE workspace_id=? AND provider_id=? AND account_id=?""",
                (next_run_at, failures, outcome_category, now, workspace_id, row[0], row[1]))
            db.execute("COMMIT")

    def mark_stale(self, *, actor: Any, workspace_id: str, older_than_seconds: int) -> int:
        self._allowed(actor, workspace_id, "integrations:manage")
        if type(older_than_seconds) is not int or not 30 <= older_than_seconds <= 86400:
            raise ValueError("older_than_seconds must be from 30 to 86400")
        cutoff = int(self._clock()) - older_than_seconds
        with self._connect() as db:
            cursor = db.execute("""UPDATE workspace_oauth_refresh_cycles
                SET status='stale',finished_at=?,outcome_category='interrupted'
                WHERE workspace_id=? AND status='active' AND heartbeat_at<?""",
                (int(self._clock()), workspace_id, cutoff))
            return cursor.rowcount

    def resolve_stale(self, *, actor: Any, workspace_id: str, cycle_id: str) -> None:
        self._allowed(actor, workspace_id, "integrations:manage")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT provider_id,account_id FROM workspace_oauth_refresh_cycles
                WHERE cycle_id=? AND workspace_id=? AND status='stale'""",
                (cycle_id, workspace_id)).fetchone()
            if row is None:
                raise WorkspaceOAuthRefreshLedgerError("stale refresh cycle not found")
            db.execute("""UPDATE workspace_oauth_refresh_cycles SET status='resolved'
                WHERE cycle_id=? AND workspace_id=? AND status='stale'""",
                (cycle_id, workspace_id))
            # A stale process may have reached the provider before disappearing.
            # Never make its refresh token automatically reusable.
            db.execute("""UPDATE workspace_oauth_refresh_schedule SET next_run_at=?,
                last_status='stale_resolved_reauthorization_required',updated_at=?,
                consecutive_failures=consecutive_failures+1
                WHERE workspace_id=? AND provider_id=? AND account_id=?""",
                (9223372036854775807, now, workspace_id, row[0], row[1]))
            db.execute("""INSERT INTO workspace_oauth_refresh_audit
                (event_id,workspace_id,actor_id,action,provider_id,account_id,cycle_id,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (uuid.uuid4().hex, workspace_id, self._actor_id(actor),
                 "stale_cycle.quarantined", row[0], row[1], cycle_id, now))
            db.execute("COMMIT")

    def reschedule_after_reauthorization(
        self, *, actor: Any, workspace_id: str, provider_id: str,
        account_id: str, expected_updated_at: int, next_run_at: int,
    ) -> None:
        """Release quarantine only when host confirms a fresh credential generation."""
        self._allowed(actor, workspace_id, "integrations:manage")
        provider, account = self._provider_account(provider_id, account_id)
        if (type(expected_updated_at) is not int or expected_updated_at < 0
                or type(next_run_at) is not int or next_run_at < 0):
            raise ValueError("invalid_schedule_version")
        if self._reauthorization_check is None:
            raise WorkspaceOAuthRefreshDenied("reauthorization confirmation unavailable")
        try:
            confirmed = self._reauthorization_check(actor, workspace_id, provider, account) is True
        except Exception:
            confirmed = False
        if not confirmed:
            raise WorkspaceOAuthRefreshDenied("fresh credential confirmation required")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""UPDATE workspace_oauth_refresh_schedule
                SET next_run_at=?,consecutive_failures=0,last_status='reauthorized',
                    updated_at=?
                WHERE workspace_id=? AND provider_id=? AND account_id=?
                  AND updated_at=? AND last_status IN (
                    'stale_resolved_reauthorization_required','uncertain',
                    'permanent','interrupted'
                  )""",
                (next_run_at, now, workspace_id, provider, account, expected_updated_at))
            if cursor.rowcount != 1:
                db.execute("ROLLBACK")
                raise WorkspaceOAuthRefreshLedgerError("schedule changed or is not quarantined")
            db.execute("""INSERT INTO workspace_oauth_refresh_audit
                (event_id,workspace_id,actor_id,action,provider_id,account_id,cycle_id,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (uuid.uuid4().hex, workspace_id, self._actor_id(actor),
                 "schedule.reauthorized", provider, account, None, now))
            db.execute("COMMIT")

    @staticmethod
    def _actor_id(actor: Any) -> str:
        value = getattr(actor, "user_id", None)
        if not isinstance(value, str) or not value or len(value) > 200:
            raise WorkspaceOAuthRefreshDenied("authenticated actor identity unavailable")
        return value

    def dashboard(self, *, actor: Any, workspace_id: str, limit: int = 100) -> dict[str, Any]:
        self._allowed(actor, workspace_id, "integrations:read")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        now = int(self._clock())
        with self._connect() as db:
            rows = db.execute("""SELECT provider_id,account_id,next_run_at,
                consecutive_failures,last_status,updated_at
                FROM workspace_oauth_refresh_schedule WHERE workspace_id=?
                ORDER BY next_run_at,provider_id,account_id LIMIT ?""",
                (workspace_id, limit)).fetchall()
            counts = db.execute("""SELECT
                SUM(CASE WHEN status='active' THEN 1 ELSE 0 END),
                SUM(CASE WHEN status='stale' THEN 1 ELSE 0 END),
                SUM(CASE WHEN status='completed' AND finished_at>=? THEN 1 ELSE 0 END),
                SUM(CASE WHEN status='completed' AND outcome_category NOT IN ('none','not_due')
                    AND finished_at>=? THEN 1 ELSE 0 END)
                FROM workspace_oauth_refresh_cycles WHERE workspace_id=?""",
                (now-86400, now-86400, workspace_id)).fetchone()
        schedules = [{
            "provider_id": row[0], "account_id": row[1], "next_run_at": row[2],
            "consecutive_failures": row[3], "last_status": row[4], "updated_at": row[5],
            "quarantined": row[2] == 9223372036854775807,
        } for row in rows]
        return {
            "schedules": schedules, "active_cycles": int(counts[0] or 0),
            "stale_cycles": int(counts[1] or 0),
            "completed_24h": int(counts[2] or 0), "failed_24h": int(counts[3] or 0),
            "schedule_limit": limit, "generated_at": now,
        }

    def audit_events(self, *, actor: Any, workspace_id: str, limit: int = 100) -> tuple[dict[str, Any], ...]:
        self._allowed(actor, workspace_id, "workspace:audit:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,actor_id,action,provider_id,
                account_id,cycle_id,created_at FROM workspace_oauth_refresh_audit
                WHERE workspace_id=? ORDER BY created_at DESC,event_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return tuple({
            "event_id": row[0], "actor_id": row[1], "action": row[2],
            "provider_id": row[3], "account_id": row[4], "cycle_id": row[5],
            "created_at": row[6],
        } for row in rows)
