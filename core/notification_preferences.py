"""Owner-scoped notification consent and trusted channel bindings.

The application host provisions channel references only after authenticating a
provider destination. User-facing preference changes can enable or disable
those pre-provisioned channels; they cannot supply or replace destinations.
SQLite storage is single-host/local-filesystem only.
"""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

_CHANNELS = frozenset({"email", "push", "in_app"})
_OWNER = re.compile(r"^[^\x00\s][^\x00]{0,199}$")
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}$")


class NotificationPreferenceStore:
    """Persist explicit per-owner consent for host-authorized destinations."""

    def __init__(self, path: str | Path):
        raw = Path(path).expanduser()
        if raw.is_symlink():
            raise ValueError("notification preference database must not be a symlink.")
        raw.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = raw.parent.resolve() / raw.name
        if self.path.exists() and (self.path.is_symlink() or not self.path.is_file()):
            raise ValueError("notification preference database must be a regular file.")
        with closing(self._connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS notification_channel_bindings (
                    owner_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    destination_ref TEXT NOT NULL,
                    authorized_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, channel)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS notification_preferences (
                    owner_id TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, channel),
                    FOREIGN KEY(owner_id, channel)
                      REFERENCES notification_channel_bindings(owner_id, channel)
                      ON DELETE CASCADE
                )
            """)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 10000")
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @staticmethod
    def _owner(value: str) -> str:
        if not isinstance(value, str) or not _OWNER.fullmatch(value):
            raise ValueError("owner_id is invalid.")
        return value

    @staticmethod
    def _channel(value: str) -> str:
        if value not in _CHANNELS:
            raise ValueError("unsupported notification channel.")
        return value

    @staticmethod
    def _timestamp(value=None) -> str:
        from datetime import datetime, timezone
        stamp = value or datetime.now(timezone.utc)
        if not isinstance(stamp, datetime) or stamp.tzinfo is None:
            raise ValueError("now must be timezone-aware.")
        return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")

    def bind_authorized_channel(
        self, *, owner_id: str, channel: str, destination_ref: str, now=None,
    ) -> None:
        """Host-only provisioning hook; destination_ref is never user supplied."""
        owner_id = self._owner(owner_id)
        channel = self._channel(channel)
        if not isinstance(destination_ref, str) or not _REF.fullmatch(destination_ref):
            raise ValueError("destination_ref is invalid.")
        timestamp = self._timestamp(now)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("""
                SELECT destination_ref FROM notification_channel_bindings
                WHERE owner_id=? AND channel=?
            """, (owner_id, channel)).fetchone()
            changed = current is None or current["destination_ref"] != destination_ref
            db.execute("""
                INSERT INTO notification_channel_bindings
                    (owner_id, channel, destination_ref, authorized_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(owner_id, channel) DO UPDATE SET
                    destination_ref=excluded.destination_ref,
                    authorized_at=CASE
                        WHEN destination_ref != excluded.destination_ref
                        THEN excluded.authorized_at ELSE authorized_at END
            """, (owner_id, channel, destination_ref, timestamp))
            if changed:
                # A changed binding invalidates prior consent; require a fresh opt-in.
                db.execute("""
                    INSERT INTO notification_preferences(owner_id, channel, enabled, updated_at)
                    VALUES (?, ?, 0, ?)
                    ON CONFLICT(owner_id, channel) DO UPDATE SET
                        enabled=0, updated_at=excluded.updated_at
                """, (owner_id, channel, timestamp))
            db.commit()

    def set_enabled(self, *, owner_id: str, channel: str, enabled: bool, now=None) -> dict:
        owner_id = self._owner(owner_id)
        channel = self._channel(channel)
        if type(enabled) is not bool:
            raise ValueError("enabled must be boolean.")
        timestamp = self._timestamp(now)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            binding = db.execute("""
                SELECT destination_ref FROM notification_channel_bindings
                WHERE owner_id=? AND channel=?
            """, (owner_id, channel)).fetchone()
            if binding is None and enabled:
                db.rollback()
                raise LookupError("authorized_channel_not_found")
            if binding is None:
                db.commit()
                return {"channel": channel, "enabled": False, "authorized": False}
            db.execute("""
                INSERT INTO notification_preferences(owner_id, channel, enabled, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(owner_id, channel) DO UPDATE SET
                    enabled=excluded.enabled, updated_at=excluded.updated_at
            """, (owner_id, channel, int(enabled), timestamp))
            db.commit()
        return {"channel": channel, "enabled": enabled, "authorized": True}

    def preferences(self, *, owner_id: str) -> list[dict]:
        owner_id = self._owner(owner_id)
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT b.channel, COALESCE(p.enabled, 0) AS enabled,
                       b.authorized_at, p.updated_at
                FROM notification_channel_bindings b
                LEFT JOIN notification_preferences p
                  ON p.owner_id=b.owner_id AND p.channel=b.channel
                WHERE b.owner_id=? ORDER BY b.channel
            """, (owner_id,)).fetchall()
        return [{
            "channel": row["channel"], "enabled": bool(row["enabled"]),
            "authorized": True, "authorized_at": row["authorized_at"],
            "updated_at": row["updated_at"],
        } for row in rows]

    def is_enabled(self, *, owner_id: str, channel: str) -> bool:
        owner_id = self._owner(owner_id)
        channel = self._channel(channel)
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT p.enabled FROM notification_preferences p
                JOIN notification_channel_bindings b
                  ON b.owner_id=p.owner_id AND b.channel=p.channel
                WHERE p.owner_id=? AND p.channel=?
            """, (owner_id, channel)).fetchone()
        return row is not None and row["enabled"] == 1

    def enabled_destination_ref(self, *, owner_id: str, channel: str) -> str | None:
        """Return the trusted destination only when explicit consent is enabled."""
        owner_id = self._owner(owner_id)
        channel = self._channel(channel)
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT b.destination_ref
                FROM notification_channel_bindings b
                JOIN notification_preferences p
                  ON p.owner_id=b.owner_id AND p.channel=b.channel
                WHERE b.owner_id=? AND b.channel=? AND p.enabled=1
            """, (owner_id, channel)).fetchone()
        return None if row is None else row["destination_ref"]

    def authorized_destination_ref(self, *, owner_id: str, channel: str) -> str | None:
        """Trusted host adapter lookup; callers must check is_enabled first."""
        owner_id = self._owner(owner_id)
        channel = self._channel(channel)
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT destination_ref FROM notification_channel_bindings
                WHERE owner_id=? AND channel=?
            """, (owner_id, channel)).fetchone()
        return None if row is None else row["destination_ref"]
