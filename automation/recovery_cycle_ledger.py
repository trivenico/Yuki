"""Owner-scoped durable lifecycle and summaries for finite recovery cycles."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import sqlite3
import uuid

from core.sqlite_file_security import prepare_private_sqlite_path


class RecoveryCycleLedgerError(RuntimeError):
    """A recovery cycle lifecycle operation failed."""


class RecoveryCycleLedgerDenied(PermissionError):
    """The caller is not authorized to access recovery-cycle records."""


class RecoveryCycleAlreadyActive(RecoveryCycleLedgerError):
    """An active cycle already exists for this tenant."""


class RecoveryCycleLedger:
    """Persist tenant-scoped cycle state without task IDs or exception contents."""

    def __init__(self, database_path: str, *, authorize, interrupt_authorize=None,
                 resolve_authorize=None) -> None:
        if not callable(authorize):
            raise TypeError("trusted authorize callback is required")
        if interrupt_authorize is not None and not callable(interrupt_authorize):
            raise TypeError("interrupt_authorize must be callable")
        if resolve_authorize is not None and not callable(resolve_authorize):
            raise TypeError("resolve_authorize must be callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        self._interrupt_authorize = interrupt_authorize
        self._resolve_authorize = resolve_authorize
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
            columns = {row[1] for row in db.execute(
                "PRAGMA table_info(gate_first_recovery_cycles)"
            ).fetchall()}
            additions = {
                "status": "TEXT NOT NULL DEFAULT 'completed'",
                "started_at": "TEXT",
                "heartbeat_at": "TEXT",
                "finished_at": "TEXT",
            }
            for name, declaration in additions.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE gate_first_recovery_cycles ADD COLUMN {name} {declaration}")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_gate_first_recovery_cycles_owner_time
                ON gate_first_recovery_cycles(owner_id, created_at DESC, cycle_id DESC)
            """)
            db.execute("DROP INDEX IF EXISTS idx_gate_first_recovery_active_owner")
            db.execute("""
                CREATE UNIQUE INDEX idx_gate_first_recovery_active_owner
                ON gate_first_recovery_cycles(owner_id) WHERE status IN ('active', 'stale')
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

    @staticmethod
    def _callback_allowed(callback, actor_id: str, action: str) -> bool:
        try:
            return callback is not None and callback(actor_id, action, "") is True
        except Exception:
            return False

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

    def _authorize_owner(self, owner: str) -> None:
        if not self._allowed(owner, "agent:recovery:observe"):
            raise RecoveryCycleLedgerDenied("recovery cycle access is not authorized")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def start_cycle(self, *, owner_id: str) -> str:
        owner = self._owner(owner_id)
        self._authorize_owner(owner)
        now = self._now()
        cycle_id = uuid.uuid4().hex
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    """INSERT INTO gate_first_recovery_cycles
                    (cycle_id, owner_id, created_at, attempted_count, recovered_count,
                     failed_count, failure_category, status, started_at, heartbeat_at)
                    VALUES (?, ?, ?, 0, 0, 0, 'none', 'active', ?, ?)""",
                    (cycle_id, owner, now, now, now),
                )
        except sqlite3.IntegrityError as exc:
            raise RecoveryCycleAlreadyActive("a recovery cycle is already active for this tenant") from exc
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("recovery cycle could not be started") from exc
        return cycle_id

    def heartbeat(self, *, owner_id: str, cycle_id: str) -> None:
        owner = self._owner(owner_id)
        self._authorize_owner(owner)
        if not isinstance(cycle_id, str) or not cycle_id or len(cycle_id) > 64:
            raise ValueError("cycle_id must be bounded text")
        try:
            with self._connect() as db:
                cursor = db.execute(
                    "UPDATE gate_first_recovery_cycles SET heartbeat_at=? "
                    "WHERE cycle_id=? AND owner_id=? AND status='active'",
                    (self._now(), cycle_id, owner),
                )
                if cursor.rowcount != 1:
                    raise RecoveryCycleLedgerError("active recovery cycle was not found")
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("recovery cycle heartbeat failed") from exc

    def finish_cycle(self, *, owner_id: str, cycle_id: str, attempted_count: int,
                     recovered_count: int, failed_count: int, status: str = "completed") -> None:
        owner = self._owner(owner_id)
        self._authorize_owner(owner)
        counts = (attempted_count, recovered_count, failed_count)
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("cycle counts must be non-negative integers")
        if recovered_count + failed_count != attempted_count:
            raise ValueError("recovered and failed counts must equal attempted count")
        if status not in {"completed", "failed", "interrupted"}:
            raise ValueError("invalid terminal recovery cycle status")
        category = "none" if failed_count == 0 else "recovery_failed"
        try:
            with self._connect() as db:
                cursor = db.execute(
                    """UPDATE gate_first_recovery_cycles
                    SET attempted_count=?, recovered_count=?, failed_count=?,
                        failure_category=?, status=?, finished_at=?
                    WHERE cycle_id=? AND owner_id=? AND status='active'""",
                    (*counts, category, status, self._now(), cycle_id, owner),
                )
                if cursor.rowcount != 1:
                    raise RecoveryCycleLedgerError("active recovery cycle was not found")
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("recovery cycle could not be finished") from exc

    def interrupt_cycle(self, *, owner_id: str, cycle_id: str) -> None:
        owner = self._owner(owner_id)
        self._authorize_owner(owner)
        if not isinstance(cycle_id, str) or not cycle_id or len(cycle_id) > 64:
            raise ValueError("cycle_id must be bounded text")
        try:
            with self._connect() as db:
                cursor = db.execute(
                    """UPDATE gate_first_recovery_cycles
                    SET status='interrupted', failure_category='cycle_interrupted', finished_at=?
                    WHERE cycle_id=? AND owner_id=? AND status='active'""",
                    (self._now(), cycle_id, owner),
                )
                if cursor.rowcount != 1:
                    raise RecoveryCycleLedgerError("active recovery cycle was not found")
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("recovery cycle interruption could not be recorded") from exc

    def mark_stale(self, *, actor_id: str, older_than_seconds: int) -> int:
        owner = self._owner(actor_id)
        if not self._callback_allowed(
                self._interrupt_authorize, owner, "agent:recovery:cycle:interrupt"):
            raise RecoveryCycleLedgerDenied("recovery cycle interruption is not authorized")
        if type(older_than_seconds) is not int or not 1 <= older_than_seconds <= 86400:
            raise ValueError("older_than_seconds must be from 1 to 86400")
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=older_than_seconds)).isoformat()
        try:
            with self._connect() as db:
                cursor = db.execute(
                    """UPDATE gate_first_recovery_cycles
                    SET status='stale', failure_category='heartbeat_expired', finished_at=?
                    WHERE owner_id=? AND status='active' AND heartbeat_at < ?""",
                    (self._now(), owner, cutoff),
                )
                return cursor.rowcount
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("stale recovery cycles could not be marked") from exc

    def resolve_stale(self, *, actor_id: str, cycle_id: str) -> None:
        """Release a stale-cycle lock only after an explicit operator decision."""
        owner = self._owner(actor_id)
        if not self._callback_allowed(
                self._resolve_authorize, owner, "agent:recovery:cycle:resolve"):
            raise RecoveryCycleLedgerDenied("stale recovery cycle resolution is not authorized")
        if not isinstance(cycle_id, str) or not cycle_id or len(cycle_id) > 64:
            raise ValueError("cycle_id must be bounded text")
        try:
            with self._connect() as db:
                cursor = db.execute(
                    """UPDATE gate_first_recovery_cycles
                    SET status='interrupted', failure_category='stale_resolved_interrupted',
                        finished_at=?
                    WHERE cycle_id=? AND owner_id=? AND status='stale'""",
                    (self._now(), cycle_id, owner),
                )
                if cursor.rowcount != 1:
                    raise RecoveryCycleLedgerError("stale recovery cycle was not found")
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("stale recovery cycle could not be resolved") from exc

    def record(self, *, owner_id: str, attempted_count: int,
               recovered_count: int, failed_count: int) -> str:
        """Compatibility helper for callers recording an already-finished cycle."""
        counts = (attempted_count, recovered_count, failed_count)
        if any(type(value) is not int or value < 0 for value in counts):
            raise ValueError("cycle counts must be non-negative integers")
        if recovered_count + failed_count != attempted_count:
            raise ValueError("recovered and failed counts must equal attempted count")
        cycle_id = self.start_cycle(owner_id=owner_id)
        self.finish_cycle(
            owner_id=owner_id, cycle_id=cycle_id,
            attempted_count=attempted_count, recovered_count=recovered_count,
            failed_count=failed_count,
        )
        return cycle_id

    def list_for_owner(self, *, actor_id: str, limit: int = 50) -> tuple[dict, ...]:
        owner = self._owner(actor_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be an integer from 1 to 200")
        self._authorize_owner(owner)
        try:
            with self._connect() as db:
                rows = db.execute(
                    """SELECT cycle_id, created_at, attempted_count, recovered_count,
                    failed_count, failure_category, status, started_at, heartbeat_at, finished_at
                    FROM gate_first_recovery_cycles WHERE owner_id=?
                    ORDER BY created_at DESC, cycle_id DESC LIMIT ?""",
                    (owner, limit),
                ).fetchall()
        except sqlite3.Error as exc:
            raise RecoveryCycleLedgerError("recovery cycle summaries could not be read") from exc
        keys = ("cycle_id", "created_at", "attempted_count", "recovered_count",
                "failed_count", "failure_category", "status", "started_at",
                "heartbeat_at", "finished_at")
        return tuple(dict(zip(keys, row)) for row in rows)
