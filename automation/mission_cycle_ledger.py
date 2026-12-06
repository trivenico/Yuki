"""Durable owner-scoped lifecycle ledger for host-invoked mission cycles.

Cycle records are operational telemetry, not authority over workflow tasks or
mission acceptance. A host explicitly starts, heartbeats, and finishes cycles.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re
import sqlite3
import uuid
from typing import Any, Callable

from automation.workflow_store import WorkflowRunStore

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_TERMINAL = {"completed", "stopped", "failed", "interrupted"}
_STATUSES = {"running", *_TERMINAL}


class MissionCycleConflict(RuntimeError):
    """A cycle transition or idempotency key conflicts with durable state."""


class MissionCycleLedger:
    """Append-only identity plus controlled lifecycle transitions in shared SQLite."""

    def __init__(
        self, workflow_store: WorkflowRunStore, *,
        authorize: Callable[[str, str, str], bool],
    ) -> None:
        if not isinstance(workflow_store, WorkflowRunStore):
            raise TypeError("workflow_store must be a WorkflowRunStore")
        if not callable(authorize):
            raise TypeError("a trusted cycle authorization callback is required")
        self.database_path = workflow_store.database_path
        self._authorize = authorize
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_execution_cycles (
                    cycle_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    mission_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('running','completed','stopped','failed','interrupted')),
                    max_tasks INTEGER NOT NULL CHECK(max_tasks BETWEEN 1 AND 50),
                    started_at TEXT NOT NULL,
                    heartbeat_at TEXT NOT NULL,
                    finished_at TEXT,
                    report_json TEXT,
                    error_code TEXT,
                    version INTEGER NOT NULL CHECK(version >= 1),
                    execution_claimed INTEGER NOT NULL DEFAULT 0 CHECK(execution_claimed IN (0,1)),
                    UNIQUE(owner_id, mission_id, idempotency_key)
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(mission_execution_cycles)").fetchall()}
            if "execution_claimed" not in columns:
                db.execute("ALTER TABLE mission_execution_cycles ADD COLUMN execution_claimed INTEGER NOT NULL DEFAULT 0")
            db.execute("CREATE TABLE IF NOT EXISTS mission_cycle_alerts (alert_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, mission_id TEXT NOT NULL, alert_type TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','acknowledged','resolved')), observed_value INTEGER NOT NULL, threshold INTEGER NOT NULL, opened_at TEXT NOT NULL, updated_at TEXT NOT NULL, acknowledged_at TEXT, resolved_at TEXT)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_cycle_alert_scope ON mission_cycle_alerts(owner_id, mission_id, opened_at DESC)")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cycle_alert_dedupe ON mission_cycle_alerts(owner_id, mission_id, alert_type) WHERE status IN ('active','acknowledged')")
            db.execute("CREATE TABLE IF NOT EXISTS mission_cycle_alert_events (event_id INTEGER PRIMARY KEY AUTOINCREMENT, alert_id TEXT NOT NULL, owner_id TEXT NOT NULL, mission_id TEXT NOT NULL, alert_type TEXT NOT NULL, transition TEXT NOT NULL, observed_value INTEGER NOT NULL, threshold INTEGER NOT NULL, occurred_at TEXT NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_cycle_alert_events_scope ON mission_cycle_alert_events(owner_id, mission_id, event_id)")
            db.execute("CREATE TRIGGER IF NOT EXISTS trg_cycle_alert_events_no_update BEFORE UPDATE ON mission_cycle_alert_events BEGIN SELECT RAISE(ABORT, 'immutable'); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS trg_cycle_alert_events_no_delete BEFORE DELETE ON mission_cycle_alert_events BEGIN SELECT RAISE(ABORT, 'immutable'); END")
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_execution_cycle_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cycle_id TEXT NOT NULL, owner_id TEXT NOT NULL, mission_id TEXT NOT NULL,
                    event_type TEXT NOT NULL, occurred_at TEXT NOT NULL,
                    status TEXT NOT NULL, details_json TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_cycle_events_scope ON mission_execution_cycle_events(owner_id, mission_id, cycle_id, event_id)")
            db.execute("CREATE TRIGGER IF NOT EXISTS trg_cycle_events_no_update BEFORE UPDATE ON mission_execution_cycle_events BEGIN SELECT RAISE(ABORT, 'immutable'); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS trg_cycle_events_no_delete BEFORE DELETE ON mission_execution_cycle_events BEGIN SELECT RAISE(ABORT, 'immutable'); END")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_mission_cycles_owner_mission
                ON mission_execution_cycles(owner_id, mission_id, started_at DESC)
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _owner(value: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
            raise ValueError("owner_id must be bounded non-empty text")
        return value.strip()

    @staticmethod
    def _id(value: str, field: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{field} must be a bounded identifier")
        return value

    def _require(self, owner: str, action: str, mission_id: str) -> None:
        try:
            allowed = self._authorize(owner, action, mission_id)
        except Exception as exc:
            raise PermissionError("mission cycle authorization is unavailable") from exc
        if allowed is not True:
            raise PermissionError("mission cycle action is not authorized")

    @staticmethod
    def _record(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "cycle_id": row["cycle_id"], "owner_id": row["owner_id"],
            "mission_id": row["mission_id"], "status": row["status"],
            "max_tasks": row["max_tasks"], "started_at": row["started_at"],
            "heartbeat_at": row["heartbeat_at"], "finished_at": row["finished_at"],
            "report": json.loads(row["report_json"]) if row["report_json"] else None,
            "error_code": row["error_code"], "version": row["version"],
            "execution_claimed": bool(row["execution_claimed"]),
        }

    def start(
        self, *, owner_id: str, mission_id: str, idempotency_key: str,
        max_tasks: int,
    ) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        key = self._id(idempotency_key, "idempotency_key")
        if type(max_tasks) is not int or not 1 <= max_tasks <= 50:
            raise ValueError("max_tasks must be between 1 and 50")
        self._require(owner, "mission:cycle:start", mission)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? AND idempotency_key=?",
                (owner, mission, key),
            ).fetchone()
            if existing:
                if existing["max_tasks"] != max_tasks:
                    raise MissionCycleConflict("idempotency key was reused with a different task budget")
                return self._record(existing)
            cycle_id = uuid.uuid4().hex
            db.execute("""
                INSERT INTO mission_execution_cycles(
                    cycle_id, owner_id, mission_id, idempotency_key, status,
                    max_tasks, started_at, heartbeat_at, version
                ) VALUES (?, ?, ?, ?, 'running', ?, ?, ?, 1)
            """, (cycle_id, owner, mission, key, max_tasks, now, now))
            row = db.execute(
                "SELECT * FROM mission_execution_cycles WHERE cycle_id=?", (cycle_id,)
            ).fetchone()
            self._append_event(db, row, "cycle_started", now, {"max_tasks": max_tasks})
            return self._record(row)

    def claim_execution(self, *, owner_id: str, mission_id: str, cycle_id: str) -> dict[str, Any]:
        """Atomically grant one host process the right to invoke this cycle."""
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        cid = self._id(cycle_id, "cycle_id")
        self._require(owner, "mission:cycle:write", mission)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM mission_execution_cycles WHERE cycle_id=? AND owner_id=? AND mission_id=?", (cid, owner, mission)).fetchone()
            if row is None:
                raise KeyError("mission cycle not found")
            if row["status"] != "running" or row["execution_claimed"]:
                raise MissionCycleConflict("cycle is terminal or already claimed")
            db.execute("UPDATE mission_execution_cycles SET execution_claimed=1, version=version+1 WHERE cycle_id=? AND status='running' AND execution_claimed=0", (cid,))
            updated = db.execute("SELECT * FROM mission_execution_cycles WHERE cycle_id=?", (cid,)).fetchone()
            self._append_event(db, updated, "execution_claimed", datetime.now(timezone.utc).isoformat())
            return self._record(updated)

    def heartbeat(self, *, owner_id: str, mission_id: str, cycle_id: str) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        cid = self._id(cycle_id, "cycle_id")
        self._require(owner, "mission:cycle:write", mission)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM mission_execution_cycles WHERE cycle_id=? AND owner_id=? AND mission_id=?",
                (cid, owner, mission),
            ).fetchone()
            if row is None:
                raise KeyError("mission cycle not found")
            if row["status"] != "running":
                raise MissionCycleConflict("only a running cycle can heartbeat")
            db.execute("""
                UPDATE mission_execution_cycles SET heartbeat_at=?, version=version+1
                WHERE cycle_id=? AND status='running'
            """, (now, cid))
            updated = db.execute("SELECT * FROM mission_execution_cycles WHERE cycle_id=?", (cid,)).fetchone()
            self._append_event(db, updated, "heartbeat", now)
            return self._record(updated)

    def finish(
        self, *, owner_id: str, mission_id: str, cycle_id: str,
        status: str, report: dict[str, Any], error_code: str | None = None,
    ) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        cid = self._id(cycle_id, "cycle_id")
        if status not in _TERMINAL:
            raise ValueError("finish status must be a terminal cycle state")
        if not isinstance(report, dict):
            raise ValueError("report must be an object")
        if error_code is not None and (
            not isinstance(error_code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error_code)
        ):
            raise ValueError("error_code must be a bounded machine-readable code")
        encoded = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8")) > 32 * 1024:
            raise ValueError("cycle report exceeds 32 KiB")
        self._require(owner, "mission:cycle:write", mission)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM mission_execution_cycles WHERE cycle_id=? AND owner_id=? AND mission_id=?",
                (cid, owner, mission),
            ).fetchone()
            if row is None:
                raise KeyError("mission cycle not found")
            if row["status"] != "running":
                if row["status"] == status and row["report_json"] == encoded and row["error_code"] == error_code:
                    return self._record(row)
                raise MissionCycleConflict("mission cycle is already terminal")
            db.execute("""
                UPDATE mission_execution_cycles
                SET status=?, finished_at=?, heartbeat_at=?, report_json=?,
                    error_code=?, version=version+1
                WHERE cycle_id=? AND status='running'
            """, (status, now, now, encoded, error_code, cid))
            updated = db.execute("SELECT * FROM mission_execution_cycles WHERE cycle_id=?", (cid,)).fetchone()
            self._append_event(db, updated, "cycle_finished", now, {"error_code": error_code})
            return self._record(updated)

    def interrupt_stale(
        self, *, owner_id: str, mission_id: str, heartbeat_before: str,
        max_rows: int = 50,
    ) -> tuple[dict[str, Any], ...]:
        """Mark stale running cycles interrupted; never resumes or replays work."""
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        if not isinstance(heartbeat_before, str) or not heartbeat_before:
            raise ValueError("heartbeat_before must be an ISO timestamp")
        try:
            cutoff = datetime.fromisoformat(heartbeat_before)
            if cutoff.tzinfo is None:
                raise ValueError("timezone offset is required")
            heartbeat_before = cutoff.astimezone(timezone.utc).isoformat()
        except ValueError as exc:
            raise ValueError("heartbeat_before must be an offset-aware ISO timestamp") from exc
        if type(max_rows) is not int or not 1 <= max_rows <= 50:
            raise ValueError("max_rows must be between 1 and 50")
        self._require(owner, "mission:cycle:recover", mission)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""
                SELECT cycle_id FROM mission_execution_cycles
                WHERE owner_id=? AND mission_id=? AND status='running' AND heartbeat_at<?
                ORDER BY heartbeat_at LIMIT ?
            """, (owner, mission, heartbeat_before, max_rows)).fetchall()
            ids = [row["cycle_id"] for row in rows]
            for cid in ids:
                db.execute("""
                    UPDATE mission_execution_cycles
                    SET status='interrupted', finished_at=?, version=version+1,
                        error_code='host_cycle_interrupted'
                    WHERE cycle_id=? AND status='running'
                """, (now, cid))
                updated = db.execute("SELECT * FROM mission_execution_cycles WHERE cycle_id=?", (cid,)).fetchone()
                self._append_event(db, updated, "cycle_interrupted", now, {"error_code": "host_cycle_interrupted"})
            if not ids:
                return ()
            placeholders = ",".join("?" for _ in ids)
            records = db.execute(
                f"SELECT * FROM mission_execution_cycles WHERE cycle_id IN ({placeholders}) ORDER BY started_at",
                ids,
            ).fetchall()
            return tuple(self._record(row) for row in records)

    @staticmethod
    def _append_event(db: sqlite3.Connection, row: sqlite3.Row, event_type: str, occurred_at: str, details: dict[str, Any] | None = None) -> None:
        encoded = json.dumps(details or {}, sort_keys=True, separators=(",", ":"), allow_nan=False)
        db.execute(
            "INSERT INTO mission_execution_cycle_events(cycle_id, owner_id, mission_id, event_type, occurred_at, status, details_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (row["cycle_id"], row["owner_id"], row["mission_id"], event_type, occurred_at, row["status"], encoded),
        )

    def list_events(self, *, owner_id: str, mission_id: str, cycle_id: str, limit: int = 50, before_event_id: int | None = None) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        cid = self._id(cycle_id, "cycle_id")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        if before_event_id is not None and (type(before_event_id) is not int or before_event_id < 1):
            raise ValueError("before_event_id must be a positive integer")
        self._require(owner, "mission:cycle:read", mission)
        with self._connect() as db:
            exists = db.execute("SELECT 1 FROM mission_execution_cycles WHERE cycle_id=? AND owner_id=? AND mission_id=?", (cid, owner, mission)).fetchone()
            if exists is None:
                raise KeyError("mission cycle not found")
            sql = "SELECT * FROM mission_execution_cycle_events WHERE cycle_id=? AND owner_id=? AND mission_id=?"
            params: list[Any] = [cid, owner, mission]
            if before_event_id is not None:
                sql += " AND event_id < ?"
                params.append(before_event_id)
            rows = db.execute(sql + " ORDER BY event_id DESC LIMIT ?", (*params, limit + 1)).fetchall()
        more = len(rows) > limit
        page = rows[:limit]
        return {
            "items": [{"event_id": r["event_id"], "event_type": r["event_type"], "occurred_at": r["occurred_at"], "status": r["status"], "details": json.loads(r["details_json"])} for r in page],
            "has_more": more, "next_cursor": (page[-1]["event_id"] if more and page else None),
        }

    def list_cycles(
        self, *, owner_id: str, mission_id: str, limit: int = 25,
        before_started_at: str | None = None, before_cycle_id: str | None = None,
    ) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        if (before_started_at is None) != (before_cycle_id is None):
            raise ValueError("both cursor fields must be supplied together")
        params: list[Any] = [owner, mission]
        cursor_sql = ""
        if before_started_at is not None:
            if not isinstance(before_started_at, str) or not before_started_at:
                raise ValueError("invalid cursor timestamp")
            cursor_id = self._id(before_cycle_id, "before_cycle_id")
            try:
                parsed = datetime.fromisoformat(before_started_at)
                if parsed.tzinfo is None:
                    raise ValueError("timezone required")
                before_started_at = parsed.astimezone(timezone.utc).isoformat()
            except ValueError as exc:
                raise ValueError("cursor timestamp must be offset-aware") from exc
            cursor_sql = " AND (started_at < ? OR (started_at = ? AND cycle_id < ?))"
            params.extend([before_started_at, before_started_at, cursor_id])
        self._require(owner, "mission:cycle:read", mission)
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM mission_execution_cycles WHERE owner_id=? AND mission_id=?"
                + cursor_sql + " ORDER BY started_at DESC, cycle_id DESC LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = None
        if has_more and page:
            next_cursor = {"before_started_at": page[-1]["started_at"], "before_cycle_id": page[-1]["cycle_id"]}
        return {"items": [self._record(row) for row in page], "has_more": has_more, "next_cursor": next_cursor}

    def summary(self, *, owner_id: str, mission_id: str, stale_after_seconds: int = 300) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        if type(stale_after_seconds) is not int or not 30 <= stale_after_seconds <= 86400:
            raise ValueError("stale_after_seconds must be between 30 and 86400")
        self._require(owner, "mission:cycle:read", mission)
        now = datetime.now(timezone.utc)
        from datetime import timedelta
        cutoff = (now - timedelta(seconds=stale_after_seconds)).isoformat()
        with self._connect() as db:
            rows = db.execute("SELECT status, COUNT(*) AS count FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? GROUP BY status", (owner, mission)).fetchall()
            latest = db.execute("SELECT started_at, status FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? ORDER BY started_at DESC, cycle_id DESC LIMIT 1", (owner, mission)).fetchone()
            stale = db.execute("SELECT COUNT(*) AS count FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? AND status=? AND heartbeat_at<?", (owner, mission, "running", cutoff)).fetchone()["count"]
            oldest = db.execute("SELECT heartbeat_at FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? AND status=? ORDER BY heartbeat_at ASC LIMIT 1", (owner, mission, "running")).fetchone()
            failures = db.execute("SELECT error_code, COUNT(*) AS count FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? AND error_code IS NOT NULL GROUP BY error_code ORDER BY count DESC, error_code ASC LIMIT 20", (owner, mission)).fetchall()
        counts = {state: 0 for state in sorted(_STATUSES)}
        for row in rows:
            counts[row["status"]] = row["count"]
        total = sum(counts.values())
        oldest_age = max(0, int((now - datetime.fromisoformat(oldest["heartbeat_at"])).total_seconds())) if oldest else None
        return {
            "total_cycles": total, "by_status": counts,
            "running_cycles": counts["running"], "terminal_cycles": total - counts["running"],
            "stale_running_cycles": stale, "stale_after_seconds": stale_after_seconds,
            "oldest_running_heartbeat_age_seconds": oldest_age,
            "failure_codes": [{"code": row["error_code"], "count": row["count"]} for row in failures],
            "latest_cycle": ({"started_at": latest["started_at"], "status": latest["status"]} if latest else None),
            "automatic_recovery": False, "automatic_replay": False,
        }
    @staticmethod
    def _alert_event(db, alert, transition: str, now: str) -> None:
        db.execute("INSERT INTO mission_cycle_alert_events(alert_id,owner_id,mission_id,alert_type,transition,observed_value,threshold,occurred_at) VALUES(?,?,?,?,?,?,?,?)", (alert["alert_id"], alert["owner_id"], alert["mission_id"], alert["alert_type"], transition, alert["observed_value"], alert["threshold"], now))

    def evaluate_alerts(self, *, owner_id: str, mission_id: str, stale_after_seconds: int = 300, failure_threshold: int = 3, prolonged_after_seconds: int = 1800) -> dict[str, int]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        for value, name, low, high in ((stale_after_seconds, "stale_after_seconds", 30, 86400), (failure_threshold, "failure_threshold", 1, 100), (prolonged_after_seconds, "prolonged_after_seconds", 60, 604800)):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(name + " is outside its supported bounds")
        self._require(owner, "mission:cycle:write", mission)
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        stale_cutoff = (now_dt - __import__("datetime").timedelta(seconds=stale_after_seconds)).isoformat()
        failure_cutoff = (now_dt - __import__("datetime").timedelta(hours=24)).isoformat()
        prolonged_cutoff = (now_dt - __import__("datetime").timedelta(seconds=prolonged_after_seconds)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            running_heartbeats = db.execute(
                "SELECT heartbeat_at FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? AND status=?",
                (owner, mission, "running"),
            ).fetchall()
            stale_ages = [
                max(0, int((now_dt - datetime.fromisoformat(row["heartbeat_at"])).total_seconds()))
                for row in running_heartbeats
                if row["heartbeat_at"] < stale_cutoff
            ]
            metrics = {
                "stale_heartbeat": (max(stale_ages, default=0), stale_after_seconds),
                "repeated_failures": (db.execute("SELECT COUNT(*) FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? AND status=? AND finished_at>=?", (owner, mission, "failed", failure_cutoff)).fetchone()[0], failure_threshold),
                "prolonged_execution": (db.execute("SELECT COUNT(*) FROM mission_execution_cycles WHERE owner_id=? AND mission_id=? AND status=? AND started_at<?", (owner, mission, "running", prolonged_cutoff)).fetchone()[0], 1),
            }
            counts = {"opened": 0, "updated": 0, "resolved": 0}
            for alert_type, (value, threshold) in metrics.items():
                active = db.execute("SELECT * FROM mission_cycle_alerts WHERE owner_id=? AND mission_id=? AND alert_type=? AND status IN ('active','acknowledged')", (owner, mission, alert_type)).fetchone()
                if value >= threshold and active is None:
                    aid = uuid.uuid4().hex
                    db.execute("INSERT INTO mission_cycle_alerts(alert_id,owner_id,mission_id,alert_type,status,observed_value,threshold,opened_at,updated_at) VALUES(?,?,?,?,'active',?,?,?,?)", (aid, owner, mission, alert_type, value, threshold, now, now))
                    alert = db.execute("SELECT * FROM mission_cycle_alerts WHERE alert_id=?", (aid,)).fetchone()
                    self._alert_event(db, alert, "opened", now)
                    counts["opened"] += 1
                elif value >= threshold and active is not None:
                    db.execute("UPDATE mission_cycle_alerts SET observed_value=?,threshold=?,updated_at=? WHERE alert_id=?", (value, threshold, now, active["alert_id"]))
                    counts["updated"] += 1
                elif active is not None:
                    db.execute("UPDATE mission_cycle_alerts SET status='resolved',observed_value=?,threshold=?,updated_at=?,resolved_at=? WHERE alert_id=?", (value, threshold, now, now, active["alert_id"]))
                    resolved = db.execute("SELECT * FROM mission_cycle_alerts WHERE alert_id=?", (active["alert_id"],)).fetchone()
                    self._alert_event(db, resolved, "resolved", now)
                    counts["resolved"] += 1
        return counts

    def list_alerts(self, *, owner_id: str, mission_id: str, limit: int = 50) -> tuple[dict[str, Any], ...]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        self._require(owner, "mission:cycle:read", mission)
        with self._connect() as db:
            rows = db.execute("SELECT alert_id,alert_type,status,observed_value,threshold,opened_at,updated_at,acknowledged_at,resolved_at FROM mission_cycle_alerts WHERE owner_id=? AND mission_id=? ORDER BY opened_at DESC,alert_id DESC LIMIT ?", (owner, mission, limit)).fetchall()
        return tuple(dict(row) for row in rows)

    def acknowledge_alert(self, *, owner_id: str, mission_id: str, alert_id: str) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        aid = self._id(alert_id, "alert_id")
        self._require(owner, "mission:cycle:write", mission)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM mission_cycle_alerts WHERE alert_id=? AND owner_id=? AND mission_id=?", (aid, owner, mission)).fetchone()
            if row is None:
                raise KeyError("mission cycle alert not found")
            if row["status"] == "resolved":
                raise MissionCycleConflict("resolved alerts cannot be acknowledged")
            if row["status"] == "active":
                db.execute("UPDATE mission_cycle_alerts SET status='acknowledged',acknowledged_at=?,updated_at=? WHERE alert_id=? AND status='active'", (now, now, aid))
                updated = db.execute("SELECT * FROM mission_cycle_alerts WHERE alert_id=?", (aid,)).fetchone()
                self._alert_event(db, updated, "acknowledged", now)
            else:
                updated = row
        return {"alert_id": updated["alert_id"], "alert_type": updated["alert_type"], "status": updated["status"], "acknowledged_at": updated["acknowledged_at"]}

    def list_alert_events(self, *, owner_id: str, mission_id: str, limit: int = 100, before_event_id: int | None = None) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        if before_event_id is not None and (type(before_event_id) is not int or before_event_id < 1):
            raise ValueError("before_event_id must be positive")
        self._require(owner, "mission:cycle:read", mission)
        sql = "SELECT event_id,alert_id,alert_type,transition,observed_value,threshold,occurred_at FROM mission_cycle_alert_events WHERE owner_id=? AND mission_id=?"
        params: list[Any] = [owner, mission]
        if before_event_id is not None:
            sql += " AND event_id<?"
            params.append(before_event_id)
        with self._connect() as db:
            rows = db.execute(sql + " ORDER BY event_id DESC LIMIT ?", (*params, limit + 1)).fetchall()
        more = len(rows) > limit
        page = rows[:limit]
        return {"items": [dict(row) for row in page], "has_more": more, "next_cursor": page[-1]["event_id"] if more and page else None}

    def get(self, *, owner_id: str, mission_id: str, cycle_id: str) -> dict[str, Any]:
        owner = self._owner(owner_id)
        mission = self._id(mission_id, "mission_id")
        cid = self._id(cycle_id, "cycle_id")
        self._require(owner, "mission:cycle:read", mission)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM mission_execution_cycles WHERE cycle_id=? AND owner_id=? AND mission_id=?",
                (cid, owner, mission),
            ).fetchone()
        if row is None:
            raise KeyError("mission cycle not found")
        return self._record(row)
