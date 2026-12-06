"""Durable threshold alerts for recurring automation health.

Evaluation is explicitly invoked by an authorized operator or host scheduler.
This module does not start background work, dispatch tasks, or terminate workers.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import re
import sqlite3
import uuid
from typing import Any

from automation.recurring_job_store import RecurringJobStore


@dataclass(frozen=True)
class RecurringAlertThresholds:
    stale_running: int = 1
    failed_24h: int = 3
    due_schedules: int = 10

    def __post_init__(self) -> None:
        for value in (self.stale_running, self.failed_24h, self.due_schedules):
            if type(value) is not int or not 1 <= value <= 100_000:
                raise ValueError("alert thresholds must be bounded positive integers")


class RecurringAlertService:
    _WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")
    _RULES = ("stale_running", "failed_24h", "due_schedules")

    def __init__(
        self, *, store: RecurringJobStore, database_path: str,
        authorize, thresholds: RecurringAlertThresholds = RecurringAlertThresholds(),
        clock,
    ) -> None:
        if not isinstance(store, RecurringJobStore):
            raise TypeError("a RecurringJobStore is required")
        if database_path != store.database_path:
            raise ValueError("recurring alerts must share the recurring store database")
        if not callable(authorize) or not callable(clock):
            raise TypeError("trusted authorization and clock callbacks are required")
        if not isinstance(thresholds, RecurringAlertThresholds):
            raise TypeError("invalid recurring alert thresholds")
        self._store = store
        self._path = store.database_path
        self._authorize = authorize
        self._thresholds = thresholds
        self._clock = clock
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS recurring_alerts (
                alert_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                alert_type TEXT NOT NULL, status TEXT NOT NULL,
                observed_value INTEGER NOT NULL, threshold INTEGER NOT NULL,
                opened_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                resolved_at INTEGER
            )""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_recurring_alert_active
                ON recurring_alerts(workspace_id,alert_type) WHERE status='active'""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_recurring_alert_history
                ON recurring_alerts(workspace_id,opened_at DESC,alert_id DESC)""")
            db.execute("""CREATE TABLE IF NOT EXISTS recurring_alert_events (
                event_id TEXT PRIMARY KEY, alert_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL, alert_type TEXT NOT NULL,
                transition TEXT NOT NULL, observed_value INTEGER NOT NULL,
                threshold INTEGER NOT NULL, created_at INTEGER NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_recurring_alert_events
                ON recurring_alert_events(workspace_id,created_at DESC,event_id DESC)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS recurring_alert_events_no_update
                BEFORE UPDATE ON recurring_alert_events BEGIN
                SELECT RAISE(ABORT,'recurring alert events are append-only'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS recurring_alert_events_no_delete
                BEFORE DELETE ON recurring_alert_events BEGIN
                SELECT RAISE(ABORT,'recurring alert events are append-only'); END""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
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
            raise PermissionError("recurring alert action denied")

    def evaluate(self, *, actor: Any, workspace_id: str) -> dict[str, int]:
        self._allowed(actor, workspace_id, "automation:manage")
        health = self._store.dashboard(actor=actor, workspace_id=workspace_id)
        values = {
            "stale_running": health["stale_running"],
            "failed_24h": health["last_24_hours"]["failed"],
            "due_schedules": health["due_schedules"],
        }
        thresholds = {
            "stale_running": self._thresholds.stale_running,
            "failed_24h": self._thresholds.failed_24h,
            "due_schedules": self._thresholds.due_schedules,
        }
        now = int(self._clock())
        opened = resolved = updated = 0
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for rule in self._RULES:
                value, threshold = values[rule], thresholds[rule]
                active = db.execute("""SELECT alert_id FROM recurring_alerts
                    WHERE workspace_id=? AND alert_type=? AND status='active'""",
                    (workspace_id, rule)).fetchone()
                if value >= threshold and active is None:
                    alert_id = uuid.uuid4().hex
                    db.execute("""INSERT INTO recurring_alerts
                        (alert_id,workspace_id,alert_type,status,observed_value,threshold,opened_at,updated_at)
                        VALUES(?,?,?,'active',?,?,?,?)""",
                        (alert_id, workspace_id, rule, value, threshold, now, now))
                    self._event(db, alert_id, workspace_id, rule, "opened", value, threshold, now)
                    opened += 1
                elif value >= threshold:
                    db.execute("""UPDATE recurring_alerts SET observed_value=?,threshold=?,updated_at=?
                        WHERE alert_id=? AND status='active'""",
                        (value, threshold, now, active["alert_id"]))
                    updated += 1
                elif active is not None:
                    db.execute("""UPDATE recurring_alerts SET status='resolved',observed_value=?,
                        threshold=?,updated_at=?,resolved_at=? WHERE alert_id=? AND status='active'""",
                        (value, threshold, now, now, active["alert_id"]))
                    self._event(db, active["alert_id"], workspace_id, rule,
                                "resolved", value, threshold, now)
                    resolved += 1
            db.execute("COMMIT")
        return {"opened": opened, "resolved": resolved, "updated": updated}

    @staticmethod
    def _event(db, alert_id, workspace_id, rule, transition, value, threshold, now):
        db.execute("""INSERT INTO recurring_alert_events
            (event_id,alert_id,workspace_id,alert_type,transition,observed_value,threshold,created_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, alert_id, workspace_id, rule, transition, value, threshold, now))

    def list_alerts(self, *, actor: Any, workspace_id: str, limit: int = 100):
        self._allowed(actor, workspace_id, "automation:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("""SELECT alert_id,alert_type,status,observed_value,threshold,
                opened_at,updated_at,resolved_at FROM recurring_alerts
                WHERE workspace_id=? ORDER BY opened_at DESC,alert_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return tuple(dict(row) for row in rows)

    def list_events(self, *, actor: Any, workspace_id: str, limit: int = 100):
        self._allowed(actor, workspace_id, "workspace:audit:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,alert_id,alert_type,transition,
                observed_value,threshold,created_at FROM recurring_alert_events
                WHERE workspace_id=? ORDER BY created_at DESC,event_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return tuple(dict(row) for row in rows)
