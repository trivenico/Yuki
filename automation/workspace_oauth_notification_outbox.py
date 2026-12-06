"""Durable, workspace-scoped notification outbox for OAuth refresh alert events.

Destinations and delivery credentials remain in trusted host configuration. This
module stores only destination identifiers and bounded, sanitized alert payloads.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sqlite3
import uuid
from typing import Any, Callable

from core.sqlite_file_security import prepare_private_sqlite_path


class WorkspaceOAuthNotificationOutbox:
    _WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")
    _DESTINATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    _CHANNELS = frozenset({"email", "slack", "webhook"})

    def __init__(
        self, *, database_path: str, authorize: Callable[[Any, str, str], bool],
        destinations_for_workspace: Callable[[Any, str], Any],
        deliver: Callable[[str, str, dict[str, Any], str], bool],
        clock: Callable[[], int], max_attempts: int = 8,
        lease_seconds: int = 60,
    ) -> None:
        if not isinstance(database_path, str) or not database_path:
            raise ValueError("database_path is required")
        if not all(callable(x) for x in (authorize, destinations_for_workspace, deliver, clock)):
            raise TypeError("trusted callbacks are required")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be from 1 to 20")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be from 5 to 3600")
        self._path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        self._destinations = destinations_for_workspace
        self._deliver = deliver
        self._clock = clock
        self._max_attempts = max_attempts
        self._lease_seconds = lease_seconds
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_notification_outbox (
                outbox_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
                event_id TEXT NOT NULL, destination_id TEXT NOT NULL, channel TEXT NOT NULL,
                payload_json TEXT NOT NULL, status TEXT NOT NULL,
                attempts INTEGER NOT NULL, next_attempt_at INTEGER NOT NULL,
                lease_until INTEGER, lease_token TEXT, last_error_category TEXT,
                created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                UNIQUE(event_id,destination_id)
            )""")
            columns = {row[1] for row in db.execute(
                "PRAGMA table_info(workspace_oauth_notification_outbox)"
            )}
            if "lease_token" not in columns:
                db.execute("ALTER TABLE workspace_oauth_notification_outbox ADD COLUMN lease_token TEXT")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_oauth_notification_due
                ON workspace_oauth_notification_outbox(workspace_id,status,next_attempt_at,created_at)""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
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
            raise PermissionError("workspace notification action denied")

    @classmethod
    def _event_payload(cls, event: dict[str, Any]) -> dict[str, Any]:
        required = {"event_id", "alert_id", "alert_type", "transition",
                    "observed_value", "threshold", "created_at"}
        if not isinstance(event, dict) or set(event) != required:
            raise ValueError("invalid alert event")
        if (not isinstance(event["event_id"], str) or not re.fullmatch(r"[0-9a-f]{32}", event["event_id"])
                or not isinstance(event["alert_id"], str) or not re.fullmatch(r"[0-9a-f]{32}", event["alert_id"])
                or event["alert_type"] not in {"stale_cycles", "failed_24h", "due_schedules"}
                or event["transition"] not in {"opened", "resolved"}
                or any(type(event[k]) is not int or event[k] < 0
                       for k in ("observed_value", "threshold", "created_at"))):
            raise ValueError("invalid alert event")
        return {key: event[key] for key in required}

    def enqueue_events(self, *, actor: Any, workspace_id: str,
                       events: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> dict[str, int]:
        self._allowed(actor, workspace_id, "integrations:manage")
        if not isinstance(events, (tuple, list)) or len(events) > 200:
            raise ValueError("events must contain at most 200 entries")
        destinations = self._destinations(actor, workspace_id)
        if not isinstance(destinations, (tuple, list)) or len(destinations) > 50:
            raise ValueError("invalid trusted notification destinations")
        normalized = []
        seen = set()
        for item in destinations:
            if not isinstance(item, dict) or set(item) != {"destination_id", "channel"}:
                raise ValueError("invalid trusted notification destination")
            destination_id, channel = item["destination_id"], item["channel"]
            if (not isinstance(destination_id, str) or not self._DESTINATION.fullmatch(destination_id)
                    or channel not in self._CHANNELS or destination_id in seen):
                raise ValueError("invalid trusted notification destination")
            seen.add(destination_id)
            normalized.append((destination_id, channel))
        payloads = [self._event_payload(event) for event in events]
        inserted = 0
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for payload in payloads:
                exists = db.execute("""SELECT alert_id,alert_type,transition,
                    observed_value,threshold,created_at
                    FROM workspace_oauth_refresh_alert_events
                    WHERE event_id=? AND workspace_id=?""",
                    (payload["event_id"], workspace_id)).fetchone()
                if exists is None:
                    raise ValueError("alert event not found in workspace")
                persisted = {
                    "event_id": payload["event_id"], "alert_id": exists[0],
                    "alert_type": exists[1], "transition": exists[2],
                    "observed_value": exists[3], "threshold": exists[4],
                    "created_at": exists[5],
                }
                if payload != persisted:
                    raise ValueError("alert event payload does not match persisted event")
                encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
                for destination_id, channel in normalized:
                    cursor = db.execute("""INSERT OR IGNORE INTO workspace_oauth_notification_outbox
                        (outbox_id,workspace_id,event_id,destination_id,channel,payload_json,status,
                         attempts,next_attempt_at,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,'pending',0,?,?,?)""",
                        (uuid.uuid4().hex, workspace_id, payload["event_id"], destination_id,
                         channel, encoded, now, now, now))
                    inserted += cursor.rowcount
            db.execute("COMMIT")
        return {"queued": inserted, "destinations": len(normalized)}

    def list_deliveries(self, *, actor: Any, workspace_id: str,
                        limit: int = 100) -> tuple[dict[str, Any], ...]:
        self._allowed(actor, workspace_id, "integrations:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        with self._connect() as db:
            rows = db.execute("""SELECT outbox_id,event_id,destination_id,channel,status,
                attempts,next_attempt_at,last_error_category,created_at,updated_at
                FROM workspace_oauth_notification_outbox WHERE workspace_id=?
                ORDER BY created_at DESC,outbox_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return tuple({
            "outbox_id": r[0], "event_id": r[1], "destination_id": r[2],
            "channel": r[3], "status": r[4], "attempts": r[5],
            "next_attempt_at": r[6], "last_error_category": r[7],
            "created_at": r[8], "updated_at": r[9],
        } for r in rows)

    def dispatch_due(self, *, actor: Any, workspace_id: str, limit: int = 20) -> dict[str, int]:
        self._allowed(actor, workspace_id, "integrations:manage")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        claimed = delivered = retried = dead = lease_lost = 0
        for _ in range(limit):
            now = int(self._clock())
            token = uuid.uuid4().hex
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""SELECT outbox_id,destination_id,channel,payload_json,attempts
                    FROM workspace_oauth_notification_outbox
                    WHERE workspace_id=? AND attempts<? AND next_attempt_at<=?
                      AND (status IN ('pending','retry') OR
                           (status='delivering' AND lease_until<=?))
                    ORDER BY created_at,outbox_id LIMIT 1""",
                    (workspace_id, self._max_attempts, now, now)).fetchone()
                if row is not None:
                    changed = db.execute("""UPDATE workspace_oauth_notification_outbox
                        SET status='delivering',lease_until=?,lease_token=?,updated_at=?
                        WHERE outbox_id=? AND (status IN ('pending','retry') OR
                        (status='delivering' AND lease_until<=?))""",
                        (now + self._lease_seconds, token, now, row[0], now)).rowcount
                    if changed != 1:
                        row = None
                db.execute("COMMIT")
            if row is None:
                break
            claimed += 1
            outbox_id, destination_id, channel, encoded, attempts = row
            payload = json.loads(encoded)
            try:
                ok = self._deliver(
                    destination_id, channel, payload,
                    payload["event_id"] + ":" + destination_id,
                ) is True
            except Exception:
                ok = False
            completed_at = int(self._clock())
            next_attempt = completed_at + min(3600, 5 * (2 ** min(attempts, 10)))
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                if ok:
                    changed = db.execute("""UPDATE workspace_oauth_notification_outbox
                        SET status='delivered',attempts=attempts+1,lease_until=NULL,lease_token=NULL,
                            last_error_category=NULL,updated_at=?
                        WHERE outbox_id=? AND status='delivering' AND lease_token=?""",
                        (completed_at, outbox_id, token)).rowcount
                    if changed:
                        delivered += 1
                    else:
                        lease_lost += 1
                elif attempts + 1 >= self._max_attempts:
                    changed = db.execute("""UPDATE workspace_oauth_notification_outbox
                        SET status='dead',attempts=attempts+1,lease_until=NULL,lease_token=NULL,
                            last_error_category='delivery_failed',updated_at=?
                        WHERE outbox_id=? AND status='delivering' AND lease_token=?""",
                        (completed_at, outbox_id, token)).rowcount
                    if changed:
                        dead += 1
                    else:
                        lease_lost += 1
                else:
                    changed = db.execute("""UPDATE workspace_oauth_notification_outbox
                        SET status='retry',attempts=attempts+1,next_attempt_at=?,lease_until=NULL,
                            lease_token=NULL,last_error_category='delivery_failed',updated_at=?
                        WHERE outbox_id=? AND status='delivering' AND lease_token=?""",
                        (next_attempt, completed_at, outbox_id, token)).rowcount
                    if changed:
                        retried += 1
                    else:
                        lease_lost += 1
                db.execute("COMMIT")
        return {
            "claimed": claimed, "delivered": delivered, "retried": retried,
            "dead": dead, "lease_lost": lease_lost,
        }