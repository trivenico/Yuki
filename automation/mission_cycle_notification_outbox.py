"""Durable notification outbox for mission-cycle alert transitions.

The host supplies trusted destination resolution and delivery callbacks. No
destination URL, credential, cycle report, or exception text is persisted here.
Dispatch is explicit; this module does not start background work.
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Any, Callable


class MissionCycleNotificationOutbox:
    _DESTINATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
    _CHANNELS = frozenset({"email", "slack", "webhook"})
    _TRANSITIONS = frozenset({"opened", "acknowledged", "resolved"})

    def __init__(
        self, *, database_path: str,
        authorize: Callable[[str, str, str], bool],
        destinations_for_mission: Callable[[str, str], Any],
        deliver: Callable[[str, str, dict[str, Any], str], bool],
        clock: Callable[[], int], max_attempts: int = 8, lease_seconds: int = 60,
    ) -> None:
        if not isinstance(database_path, str) or not database_path:
            raise ValueError("database_path is required")
        if not all(callable(cb) for cb in (authorize, destinations_for_mission, deliver, clock)):
            raise TypeError("trusted callbacks are required")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be from 1 to 20")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be from 5 to 3600")
        self._path, self._authorize = database_path, authorize
        self._destinations, self._deliver, self._clock = destinations_for_mission, deliver, clock
        self._max_attempts, self._lease_seconds = max_attempts, lease_seconds
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS mission_cycle_notification_outbox (
                outbox_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, mission_id TEXT NOT NULL,
                event_id INTEGER NOT NULL, alert_id TEXT NOT NULL, destination_id TEXT NOT NULL,
                channel TEXT NOT NULL, payload_json TEXT NOT NULL, status TEXT NOT NULL,
                attempts INTEGER NOT NULL, next_attempt_at INTEGER NOT NULL,
                lease_until INTEGER, lease_token TEXT, last_error_code TEXT,
                created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                UNIQUE(owner_id, mission_id, event_id, destination_id)
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_mission_cycle_notification_due
                ON mission_cycle_notification_outbox(owner_id,mission_id,status,next_attempt_at,created_at)""")
            db.execute("""CREATE TABLE IF NOT EXISTS mission_cycle_notification_destinations (
                owner_id TEXT NOT NULL, mission_id TEXT NOT NULL, destination_id TEXT NOT NULL,
                channel TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                updated_at INTEGER NOT NULL,
                PRIMARY KEY(owner_id,mission_id,destination_id)
            )""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS trg_mission_cycle_alert_enqueue
                AFTER INSERT ON mission_cycle_alert_events
                BEGIN
                    INSERT OR IGNORE INTO mission_cycle_notification_outbox
                    (outbox_id,owner_id,mission_id,event_id,alert_id,destination_id,channel,
                     payload_json,status,attempts,next_attempt_at,created_at,updated_at)
                    SELECT lower(hex(randomblob(16))),NEW.owner_id,NEW.mission_id,NEW.event_id,
                        NEW.alert_id,d.destination_id,d.channel,
                        json_object('event_id',NEW.event_id,'alert_id',NEW.alert_id,
                            'alert_type',NEW.alert_type,'transition',NEW.transition,
                            'observed_value',NEW.observed_value,'threshold',NEW.threshold,
                            'occurred_at',NEW.occurred_at),
                        'pending',0,CAST(strftime('%s','now') AS INTEGER),
                        CAST(strftime('%s','now') AS INTEGER),CAST(strftime('%s','now') AS INTEGER)
                    FROM mission_cycle_notification_destinations d
                    WHERE d.owner_id=NEW.owner_id AND d.mission_id=NEW.mission_id AND d.enabled=1;
                END""")

    def _connect(self):
        db = sqlite3.connect(self._path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _allowed(self, owner: str, mission: str, action: str) -> None:
        try:
            allowed = self._authorize(owner, action, mission) is True
        except Exception:
            allowed = False
        if not allowed:
            raise PermissionError("mission notification action denied")

    def prepare_mission(self, *, owner_id: str, mission_id: str) -> dict[str, int]:
        """Refresh trusted destinations before a ledger transaction emits alert events."""
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("invalid owner_id")
        if not isinstance(mission_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", mission_id):
            raise ValueError("invalid mission_id")
        self._allowed(owner_id, mission_id, "mission:cycle:write")
        destinations = self._destinations(owner_id, mission_id)
        if not isinstance(destinations, (tuple, list)) or len(destinations) > 50:
            raise ValueError("invalid trusted destinations")
        normalized, seen = [], set()
        for item in destinations:
            if not isinstance(item, dict) or set(item) != {"destination_id", "channel"}:
                raise ValueError("invalid trusted destination")
            did, channel = item["destination_id"], item["channel"]
            if not isinstance(did, str) or not self._DESTINATION.fullmatch(did) or channel not in self._CHANNELS or did in seen:
                raise ValueError("invalid trusted destination")
            seen.add(did)
            normalized.append((did, channel))
        now = int(self._clock())
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            for destination_id, channel in normalized:
                db.execute("""INSERT INTO mission_cycle_notification_destinations
                    (owner_id,mission_id,destination_id,channel,enabled,updated_at)
                    VALUES(?,?,?,?,1,?) ON CONFLICT(owner_id,mission_id,destination_id)
                    DO UPDATE SET channel=excluded.channel,enabled=1,updated_at=excluded.updated_at""",
                    (owner_id, mission_id, destination_id, channel, now))
            if normalized:
                placeholders = ",".join("?" for _ in normalized)
                destination_ids = tuple(item[0] for item in normalized)
                db.execute(f"""UPDATE mission_cycle_notification_destinations SET enabled=0,updated_at=?
                    WHERE owner_id=? AND mission_id=? AND destination_id NOT IN ({placeholders})""",
                    (now, owner_id, mission_id, *destination_ids))
                db.execute(f"""UPDATE mission_cycle_notification_outbox SET status='cancelled',
                    lease_until=NULL,lease_token=NULL,last_error_code='destination_revoked',updated_at=?
                    WHERE owner_id=? AND mission_id=? AND status IN ('pending','retry','delivering')
                    AND destination_id NOT IN ({placeholders})""",
                    (now, owner_id, mission_id, *destination_ids))
            else:
                db.execute("UPDATE mission_cycle_notification_destinations SET enabled=0,updated_at=? WHERE owner_id=? AND mission_id=?", (now, owner_id, mission_id))
                db.execute("""UPDATE mission_cycle_notification_outbox SET status='cancelled',
                    lease_until=NULL,lease_token=NULL,last_error_code='destination_revoked',updated_at=?
                    WHERE owner_id=? AND mission_id=? AND status IN ('pending','retry','delivering')""",
                    (now, owner_id, mission_id))
            db.execute("COMMIT")
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return {"destinations": len(normalized)}

    def enqueue_alert_events(self, *, owner_id: str, mission_id: str,
                             event_ids: tuple[int, ...] | list[int]) -> dict[str, int]:
        """Queue persisted alert transitions for currently trusted destinations."""
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("invalid owner_id")
        if not isinstance(mission_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", mission_id):
            raise ValueError("invalid mission_id")
        self._allowed(owner_id, mission_id, "mission:cycle:write")
        if not isinstance(event_ids, (tuple, list)) or not 1 <= len(event_ids) <= 200:
            raise ValueError("event_ids must contain 1 to 200 entries")
        if any(type(value) is not int or value < 1 for value in event_ids) or len(set(event_ids)) != len(event_ids):
            raise ValueError("invalid event_ids")
        destinations = self._destinations(owner_id, mission_id)
        if not isinstance(destinations, (tuple, list)) or len(destinations) > 50:
            raise ValueError("invalid trusted destinations")
        normalized, seen = [], set()
        for item in destinations:
            if not isinstance(item, dict) or set(item) != {"destination_id", "channel"}:
                raise ValueError("invalid trusted destination")
            did, channel = item["destination_id"], item["channel"]
            if not isinstance(did, str) or not self._DESTINATION.fullmatch(did) or channel not in self._CHANNELS or did in seen:
                raise ValueError("invalid trusted destination")
            seen.add(did)
            normalized.append((did, channel))
        now, queued = int(self._clock()), 0
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            for destination_id, channel in normalized:
                db.execute("""INSERT INTO mission_cycle_notification_destinations
                    (owner_id,mission_id,destination_id,channel,enabled,updated_at)
                    VALUES(?,?,?,?,1,?) ON CONFLICT(owner_id,mission_id,destination_id)
                    DO UPDATE SET channel=excluded.channel,enabled=1,updated_at=excluded.updated_at""",
                    (owner_id, mission_id, destination_id, channel, now))
            if normalized:
                placeholders = ",".join("?" for _ in normalized)
                destination_ids = tuple(item[0] for item in normalized)
                db.execute(f"""UPDATE mission_cycle_notification_destinations SET enabled=0,updated_at=?
                    WHERE owner_id=? AND mission_id=? AND destination_id NOT IN ({placeholders})""",
                    (now, owner_id, mission_id, *destination_ids))
                db.execute(f"""UPDATE mission_cycle_notification_outbox SET status='cancelled',
                    lease_until=NULL,lease_token=NULL,last_error_code='destination_revoked',updated_at=?
                    WHERE owner_id=? AND mission_id=? AND status IN ('pending','retry','delivering')
                    AND destination_id NOT IN ({placeholders})""",
                    (now, owner_id, mission_id, *destination_ids))
            else:
                db.execute("UPDATE mission_cycle_notification_destinations SET enabled=0,updated_at=? WHERE owner_id=? AND mission_id=?", (now, owner_id, mission_id))
                db.execute("""UPDATE mission_cycle_notification_outbox SET status='cancelled',
                    lease_until=NULL,lease_token=NULL,last_error_code='destination_revoked',updated_at=?
                    WHERE owner_id=? AND mission_id=? AND status IN ('pending','retry','delivering')""",
                    (now, owner_id, mission_id))
            for event_id in event_ids:
                row = db.execute("""SELECT alert_id,alert_type,transition,observed_value,threshold,occurred_at
                    FROM mission_cycle_alert_events WHERE event_id=? AND owner_id=? AND mission_id=?""",
                    (event_id, owner_id, mission_id)).fetchone()
                if row is None:
                    raise ValueError("alert event not found")
                if row["transition"] not in self._TRANSITIONS:
                    raise ValueError("unsupported alert transition")
                payload = {
                    "event_id": event_id, "alert_id": row["alert_id"],
                    "alert_type": row["alert_type"], "transition": row["transition"],
                    "observed_value": row["observed_value"], "threshold": row["threshold"],
                    "occurred_at": row["occurred_at"],
                }
                encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
                for destination_id, channel in normalized:
                    cur = db.execute("""INSERT OR IGNORE INTO mission_cycle_notification_outbox
                        (outbox_id,owner_id,mission_id,event_id,alert_id,destination_id,channel,
                         payload_json,status,attempts,next_attempt_at,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,'pending',0,?,?,?)""",
                        (uuid.uuid4().hex, owner_id, mission_id, event_id, row["alert_id"],
                         destination_id, channel, encoded, now, now, now))
                    queued += cur.rowcount
            db.execute("COMMIT")
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return {"queued": queued, "destinations": len(normalized)}

    def list_deliveries(self, *, owner_id: str, mission_id: str, limit: int = 100) -> tuple[dict[str, Any], ...]:
        self._allowed(owner_id, mission_id, "mission:cycle:read")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        db = self._connect()
        try:
            rows = db.execute("""SELECT outbox_id,event_id,alert_id,destination_id,channel,status,
                attempts,next_attempt_at,last_error_code,created_at,updated_at
                FROM mission_cycle_notification_outbox WHERE owner_id=? AND mission_id=?
                ORDER BY created_at DESC,outbox_id DESC LIMIT ?""", (owner_id, mission_id, limit)).fetchall()
            return tuple(dict(row) for row in rows)
        finally:
            db.close()

    def dispatch_due(self, *, owner_id: str, mission_id: str, limit: int = 20) -> dict[str, int]:
        self._allowed(owner_id, mission_id, "mission:cycle:write")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be from 1 to 100")
        report = {"claimed": 0, "delivered": 0, "retried": 0, "dead": 0, "lease_lost": 0}
        for _ in range(limit):
            now, token = int(self._clock()), uuid.uuid4().hex
            db = self._connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""SELECT o.outbox_id,o.destination_id,o.channel,o.payload_json,o.attempts
                    FROM mission_cycle_notification_outbox o
                    JOIN mission_cycle_notification_destinations d
                      ON d.owner_id=o.owner_id AND d.mission_id=o.mission_id
                     AND d.destination_id=o.destination_id AND d.enabled=1
                    WHERE o.owner_id=? AND o.mission_id=? AND o.attempts<? AND o.next_attempt_at<=?
                    AND (o.status IN ('pending','retry') OR
                    (o.status='delivering' AND o.lease_until<=?))
                    ORDER BY o.created_at,o.outbox_id LIMIT 1""",
                    (owner_id, mission_id, self._max_attempts, now, now)).fetchone()
                if row is not None:
                    changed = db.execute("""UPDATE mission_cycle_notification_outbox
                        SET status='delivering',lease_until=?,lease_token=?,updated_at=?
                        WHERE outbox_id=? AND (status IN ('pending','retry') OR
                        (status='delivering' AND lease_until<=?))""",
                        (now + self._lease_seconds, token, now, row["outbox_id"], now)).rowcount
                    if changed != 1:
                        row = None
                db.execute("COMMIT")
            finally:
                db.close()
            if row is None:
                break
            report["claimed"] += 1
            db = self._connect()
            try:
                active = db.execute("""SELECT 1 FROM mission_cycle_notification_destinations
                    WHERE owner_id=? AND mission_id=? AND destination_id=? AND enabled=1""",
                    (owner_id, mission_id, row["destination_id"])).fetchone()
                if active is None:
                    db.execute("""UPDATE mission_cycle_notification_outbox SET status='cancelled',
                        lease_until=NULL,lease_token=NULL,last_error_code='destination_revoked',updated_at=?
                        WHERE outbox_id=? AND status='delivering' AND lease_token=?""",
                        (now, row["outbox_id"], token))
                    report["lease_lost"] += 1
                    continue
            finally:
                db.close()
            payload = json.loads(row["payload_json"])
            key = f'{payload["event_id"]}:{row["destination_id"]}'
            try:
                ok = self._deliver(row["destination_id"], row["channel"], payload, key) is True
            except Exception:
                ok = False
            finished, attempt = int(self._clock()), row["attempts"] + 1
            db = self._connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                if ok:
                    state, error, due = "delivered", None, finished
                elif attempt >= self._max_attempts:
                    state, error, due = "dead", "delivery_failed", finished
                else:
                    state, error = "retry", "delivery_failed"
                    due = finished + min(3600, 5 * (2 ** min(row["attempts"], 10)))
                changed = db.execute("""UPDATE mission_cycle_notification_outbox SET status=?,
                    attempts=?,next_attempt_at=?,lease_until=NULL,lease_token=NULL,
                    last_error_code=?,updated_at=? WHERE outbox_id=? AND status='delivering'
                    AND lease_token=?""",
                    (state, attempt, due, error, finished, row["outbox_id"], token)).rowcount
                if changed:
                    report["retried" if state == "retry" else state] += 1
                else:
                    report["lease_lost"] += 1
                db.execute("COMMIT")
            finally:
                db.close()
        return report
