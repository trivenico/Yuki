"""Owner-scoped subscriptions to specialist reliability incidents.

Subscriptions are explicit, persistent, and default off. They grant no agent
control or access to another owner's data. SQLite is single-host only.
"""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

_OWNER = re.compile(r"^[^\x00\s][^\x00]{0,199}$")
_AGENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


class SpecialistIncidentSubscriptionStore:
    """Persist owner-to-specialist incident subscriptions."""

    def __init__(self, path: str | Path):
        raw = Path(path).expanduser()
        if raw.is_symlink():
            raise ValueError("subscription database must not be a symlink")
        raw.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = raw.parent.resolve() / raw.name
        if self.path.exists() and (self.path.is_symlink() or not self.path.is_file()):
            raise ValueError("subscription database must be a regular file")
        with closing(self._connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS specialist_incident_subscriptions (
                    owner_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, agent_id)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_specialist_subscriptions_agent
                ON specialist_incident_subscriptions(agent_id, enabled, owner_id)
            """)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    @staticmethod
    def _owner(value):
        if not isinstance(value, str) or not _OWNER.fullmatch(value):
            raise ValueError("owner_id_invalid")
        return value

    @staticmethod
    def _agent(value):
        if not isinstance(value, str) or not _AGENT.fullmatch(value):
            raise ValueError("agent_id_invalid")
        return value

    @staticmethod
    def _now(value=None):
        from datetime import datetime, timezone
        stamp = value or datetime.now(timezone.utc)
        if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("subscription_timestamp_must_be_aware")
        return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")

    def set_subscription(self, *, owner_id: str, agent_id: str,
                         enabled: bool, now=None) -> dict:
        owner_id, agent_id = self._owner(owner_id), self._agent(agent_id)
        if type(enabled) is not bool:
            raise ValueError("subscription_enabled_must_be_boolean")
        timestamp = self._now(now)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO specialist_incident_subscriptions
                    (owner_id, agent_id, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, agent_id) DO UPDATE SET
                    enabled=excluded.enabled, updated_at=excluded.updated_at
            """, (owner_id, agent_id, int(enabled), timestamp, timestamp))
            db.commit()
        return {"agent_id": agent_id, "enabled": enabled, "updated_at": timestamp}

    def list_subscriptions(self, *, owner_id: str) -> list[dict]:
        owner_id = self._owner(owner_id)
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT agent_id, enabled, created_at, updated_at
                FROM specialist_incident_subscriptions
                WHERE owner_id=? ORDER BY agent_id
            """, (owner_id,)).fetchall()
        return [{"agent_id": r["agent_id"], "enabled": bool(r["enabled"]),
                 "created_at": r["created_at"], "updated_at": r["updated_at"]}
                for r in rows]

    def is_enabled_for_owner(self, *, owner_id: str, agent_id: str) -> bool:
        owner_id = self._owner(owner_id)
        agent_id = self._agent(agent_id)
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT enabled FROM specialist_incident_subscriptions
                WHERE owner_id=? AND agent_id=?
            """, (owner_id, agent_id)).fetchone()
        return row is not None and row["enabled"] == 1

    def authorized_subscribers_for_agent(self, *, agent_id: str,
                                         authorization_check) -> tuple[str, ...]:
        """Return opted-in owners only while the host's visibility check allows them.

        The callback must consult the authoritative manifest/ownership store.
        If it raises, the lookup fails closed by propagating the error.
        """
        if not callable(authorization_check):
            raise TypeError("authorization_check_must_be_callable")
        return tuple(
            owner_id for owner_id in self.subscribers_for_agent(agent_id=agent_id)
            if authorization_check(owner_id=owner_id, agent_id=agent_id) is True
        )

    def subscribers_for_agent(self, *, agent_id: str) -> tuple[str, ...]:
        agent_id = self._agent(agent_id)
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT owner_id FROM specialist_incident_subscriptions
                WHERE agent_id=? AND enabled=1 ORDER BY owner_id
            """, (agent_id,)).fetchall()
        return tuple(row["owner_id"] for row in rows)
