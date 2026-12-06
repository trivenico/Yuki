"""Owner-scoped durable summaries for finite evidence-recovery cycles."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
import uuid

from core.sqlite_file_security import prepare_private_sqlite_path


class RecoveryCycleLedgerError(RuntimeError):
    """A recovery cycle summary could not be persisted or read."""


class RecoveryCycleLedgerDenied(PermissionError):
    """The caller is not authorized to access recovery-cycle summaries."""


class RecoveryCycleLedger:
    """Persist bounded cycle summaries without task IDs or exception contents."""

    def __init__(self, database_path: str, *, authorize) -> None:
        if not callable(authorize):
            raise TypeError("trusted authorize callback is required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS gate_first_recovery_cycles (
                    cycle_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    attempted_count INTEGER NOT NULL,
                    recovered_count INTEGER NOT NULL,
                    failed_count INTEGER NOT NULL,
                    failure_category TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_gate_first_recovery_cycles_owner_time
                ON gate_first_recovery_cycles(owner_id, created_at DESC, cycle_id DESC)
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _allowed(self, actor_id: str, action: str) -> bool:
        try:
            return self._authorize(actor_id, action, "") is True
        except Exception:
            return False

    @staticmethod
    def _owner(owner_id: str) -> str:
        if (not isinstance(owner_id, str) or not owner_id
                or owner_id != owner_id.strip() or len(owner_id) > 200
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)):
            raise ValueError("owner_id must be canonical bounded text")
        return owner_id

    def record(self, *, owner_id: str, attempted_count: int,
               recovered_count: int, failed_count: int) -> str:
        owner = self._owner(owner_id)
        counts = (attempted_count, recovered_count, failed_count)
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("cycle counts must be non-negative integers")
        if recovered_count + failed_count != attempted_count:
            raise ValueError("recovered and failed counts must equal attempted count")
        if not self._allowed(owner, "agent:recovery:observe"):
            raise RecoveryCycleLedgerDenied("recovery cycle recording is not authorized")
        cycle_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        category = "none" if failed_count == 0 else "recovery_failed"
        try:
            with self._connect() as db:
                db.execute(
                    "INSERT INTO gate_first_recovery_cycles VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (cycle_id, owner, now, attempted_count, recovered_count, failed_count, category),
                )
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("recovery cycle summary could not be persisted") from exc
        return cycle_id

    def list_for_owner(self, *, actor_id: str, limit: int = 50) -> tuple[dict, ...]:
        owner = self._owner(actor_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer from 1 to 200")
        if not self._allowed(owner, "agent:recovery:observe"):
            raise RecoveryCycleLedgerDenied("recovery cycle reading is not authorized")
        try:
            with self._connect() as db:
                rows = db.execute(
                    "SELECT cycle_id, created_at, attempted_count, recovered_count, "
                    "failed_count, failure_category FROM gate_first_recovery_cycles "
                    "WHERE owner_id=? ORDER BY created_at DESC, cycle_id DESC LIMIT ?",
                    (owner, limit),
                ).fetchall()
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("recovery cycle summaries could not be read") from exc
        return tuple({
            "cycle_id": row[0], "created_at": row[1],
            "attempted_count": row[2], "recovered_count": row[3],
            "failed_count": row[4], "failure_category": row[5],
        } for row in rows)
