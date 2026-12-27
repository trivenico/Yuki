"""Owner-scoped proactive notification preferences; disabled by default.

The authenticated API supplies the owner identity. This store never accepts
owner identity from notification payloads or client-controlled request fields.
"""
from __future__ import annotations

from contextlib import closing
import sqlite3
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path


class ProactiveNotificationPreferences:
    """Persist explicit per-owner notification opt-in in private SQLite."""

    def __init__(self, path: str | Path):
        self.path = prepare_private_sqlite_path(path)
        with closing(self._connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS proactive_notification_preferences (
                    owner_id TEXT PRIMARY KEY,
                    notifications_enabled INTEGER NOT NULL
                        CHECK(notifications_enabled IN (0, 1)),
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 10000")
        db.execute("PRAGMA synchronous = FULL")
        return db

    @staticmethod
    def _owner(owner_id: str) -> str:
        if (
            not isinstance(owner_id, str)
            or not owner_id.strip()
            or len(owner_id) > 200
            or any(ord(char) < 32 for char in owner_id)
        ):
            raise ValueError("owner_id must be bounded non-empty text.")
        return owner_id.strip()

    def get(self, *, owner_id: str) -> dict:
        owner = self._owner(owner_id)
        with closing(self._connect()) as db:
            row = db.execute(
                """SELECT notifications_enabled, updated_at
                   FROM proactive_notification_preferences WHERE owner_id = ?""",
                (owner,),
            ).fetchone()
        return {
            "notifications_enabled": bool(row["notifications_enabled"]) if row else False,
            "updated_at": row["updated_at"] if row else None,
        }

    def set(self, *, owner_id: str, notifications_enabled: bool) -> dict:
        owner = self._owner(owner_id)
        if type(notifications_enabled) is not bool:
            raise ValueError("notifications_enabled must be boolean.")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO proactive_notification_preferences
                    (owner_id, notifications_enabled, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(owner_id) DO UPDATE SET
                    notifications_enabled = excluded.notifications_enabled,
                    updated_at = CURRENT_TIMESTAMP
            """, (owner, int(notifications_enabled)))
            db.commit()
        return self.get(owner_id=owner)


__all__ = ["ProactiveNotificationPreferences"]
