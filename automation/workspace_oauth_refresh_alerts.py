"""Threshold-based, deduplicated workspace OAuth refresh alerts.

Evaluation is explicitly invoked by a trusted host scheduler/operator. This module
never starts background work or sends notifications.
"""
from __future__ import annotations

from dataclasses import dataclass
import sqlite3
import uuid
from contextlib import contextmanager
import re
from typing import Any

from automation.workspace_oauth_refresh_observability import WorkspaceOAuthRefreshObservability


@dataclass(frozen=True)
class RefreshAlertThresholds:
    stale_cycles: int = 1
    failed_24h: int = 3
    due_schedules: int = 10

    def __post_init__(self) -> None:
        for value in (self.stale_cycles, self.failed_24h, self.due_schedules):
            if type(value) is not int or not 1 <= value <= 100_000:
                raise ValueError("alert thresholds must be bounded positive integers")


class WorkspaceOAuthRefreshAlertService:
    _WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")
    """Persist alert transitions with one active alert per workspace and rule."""

    def __init__(
        self, *, observability: WorkspaceOAuthRefreshObservability,
        database_path: str, authorize,
        thresholds: RefreshAlertThresholds = RefreshAlertThresholds(),
        clock,
    ) -> None:
        if not isinstance(observability, WorkspaceOAuthRefreshObservability):
            raise TypeError("refresh observability is required")
        if not callable(authorize) or not callable(clock):
            raise TypeError("trusted authorization and clock callbacks are required")
        if not isinstance(thresholds, RefreshAlertThresholds):
            raise TypeError("invalid alert thresholds")
        self._observability = observability
        self._database_path = observability._ledger.database_path
        if database_path != self._database_path:
            raise ValueError("alert ledger must share the refresh ledger database")
        self._authorize = authorize
        self._thresholds = thresholds
        self._clock = clock
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_refresh_alerts (
                alert_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                alert_type TEXT NOT NULL, status TEXT NOT NULL,
                observed_value INTEGER NOT NULL, threshold INTEGER NOT NULL,
                opened_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                resolved_at INTEGER
            )""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_refresh_alert_active
                ON workspace_oauth_refresh_alerts(workspace_id,alert_type)
                WHERE status='active'""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_refresh_alert_history
                ON workspace_oauth_refresh_alerts(workspace_id,opened_at DESC,alert_id DESC)""")
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_refresh_alert_events (
                event_id TEXT PRIMARY KEY, alert_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                alert_type TEXT NOT NULL, transition TEXT NOT NULL,
                observed_value INTEGER NOT NULL, threshold INTEGER NOT NULL, created_at INTEGER NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_refresh_alert_events
                ON workspace_oauth_refresh_alert_events(workspace_id,created_at DESC,event_id DESC)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS refresh_alert_events_no_update
                BEFORE UPDATE ON workspace_oauth_refresh_alert_events BEGIN
                SELECT RAISE(ABORT,'alert events are append-only'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS refresh_alert_events_no_delete
                BEFORE DELETE ON workspace_oauth_refresh_alert_events BEGIN
                SELECT RAISE(ABORT,'alert events are append-only'); END""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self._database_path, timeout=5.0, isolation_level=None)
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
        finally:
            db.close()

    def _allowed(self, actor: Any, workspace_id: str, action: str) -> None:
        if not isinstance(workspace_id, str) or not self._WORKSPACE.fullmatch(workspace_id):
            raise ValueError("invalid_workspace_id")
        try:
            allowed = self._authorize(actor, action, workspace_id) is True
        except Exception:
            allowed = False
        if not allowed:
            raise PermissionError("workspace refresh alert action denied")

    def evaluate(self, *, actor: Any, workspace_id: str) -> dict[str, int]:
        self._allowed(actor, workspace_id, "integrations:manage")
        health = self._observability.workspace_health(actor=actor, workspace_id=workspace_id)
        rules = (
            ("stale_cycles", health.stale_cycles, self._thresholds.stale_cycles),
            ("failed_24h", health.failed_24h, self._thresholds.failed_24h),
            ("due_schedules", health.due, self._thresholds.due_schedules),
        )
        now = int(self._clock())
        opened = resolved = unchanged = 0
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            for alert_type, value, threshold in rules:
                active = db.execute("""SELECT alert_id,observed_value,threshold
                    FROM workspace_oauth_refresh_alerts
                    WHERE workspace_id=? AND alert_type=? AND status='active'""",
                    (workspace_id, alert_type)).fetchone()
                triggered = value >= threshold
                if triggered and active is None:
                    db.execute("""INSERT INTO workspace_oauth_refresh_alerts
                        (alert_id,workspace_id,alert_type,status,observed_value,threshold,opened_at,updated_at)
                        VALUES(?,?,?,'active',?,?,?,?)""",
                        (uuid.uuid4().hex, workspace_id, alert_type, value, threshold, now, now))
                    alert_id = db.execute(
                        "SELECT alert_id FROM workspace_oauth_refresh_alerts WHERE workspace_id=? AND alert_type=? AND status='active'",
                        (workspace_id, alert_type),
                    ).fetchone()[0]
                    db.execute("""INSERT INTO workspace_oauth_refresh_alert_events
                        (event_id,alert_id,workspace_id,alert_type,transition,observed_value,threshold,created_at)
                        VALUES(?,?,?,?,?,?,?,?)""",
                        (uuid.uuid4().hex, alert_id, workspace_id, alert_type, "opened", value, threshold, now))
                    opened += 1
                elif triggered and active is not None:
                    db.execute("""UPDATE workspace_oauth_refresh_alerts
                        SET observed_value=?,threshold=?,updated_at=? WHERE alert_id=? AND status='active'""",
                        (value, threshold, now, active[0]))
                    unchanged += 1
                elif not triggered and active is not None:
                    db.execute("""UPDATE workspace_oauth_refresh_alerts
                        SET status='resolved',observed_value=?,threshold=?,updated_at=?,resolved_at=?
                        WHERE alert_id=? AND status='active'""",
                        (value, threshold, now, now, active[0]))
                    db.execute("""INSERT INTO workspace_oauth_refresh_alert_events
                        (event_id,alert_id,workspace_id,alert_type,transition,observed_value,threshold,created_at)
                        VALUES(?,?,?,?,?,?,?,?)""",
                        (uuid.uuid4().hex, active[0], workspace_id, alert_type, "resolved", value, threshold, now))
                    resolved += 1
                else:
                    unchanged += 1
            db.execute("COMMIT")
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()
        return {"opened": opened, "resolved": resolved, "unchanged": unchanged}

    def list_events(self, *, actor: Any, workspace_id: str, limit: int = 100) -> tuple[dict[str, Any], ...]:
        self._allowed(actor, workspace_id, "integrations:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,alert_id,alert_type,transition,
                observed_value,threshold,created_at FROM workspace_oauth_refresh_alert_events
                WHERE workspace_id=? ORDER BY created_at DESC,event_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return tuple({
            "event_id": r[0], "alert_id": r[1], "alert_type": r[2],
            "transition": r[3], "observed_value": r[4], "threshold": r[5],
            "created_at": r[6],
        } for r in rows)

    def list_alerts(self, *, actor: Any, workspace_id: str, limit: int = 100) -> tuple[dict[str, Any], ...]:
        self._allowed(actor, workspace_id, "integrations:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        db = self._connect()
        try:
            rows = db.execute("""SELECT alert_id,alert_type,status,observed_value,
                threshold,opened_at,updated_at,resolved_at
                FROM workspace_oauth_refresh_alerts WHERE workspace_id=?
                ORDER BY opened_at DESC,alert_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        finally:
            db.close()
        return tuple({
            "alert_id": r[0], "alert_type": r[1], "status": r[2],
            "observed_value": r[3], "threshold": r[4], "opened_at": r[5],
            "updated_at": r[6], "resolved_at": r[7],
        } for r in rows)
