"""Durable, owner-scoped lifecycle for bounded child-process executions.

The ledger stores identity, hashes, timestamps, and coarse outcomes only. It
never stores payloads, credentials, handler paths, or child exception text.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import sqlite3
import uuid

from core.sqlite_file_security import prepare_private_sqlite_path


class ProcessExecutionLedgerError(RuntimeError):
    """A durable process execution lifecycle operation failed."""


class ProcessExecutionDenied(PermissionError):
    """The actor cannot access the requested process execution."""


class ProcessExecutionConflict(ProcessExecutionLedgerError):
    """An execution identifier was reused with different immutable input."""


class BoundedProcessExecutionLedger:
    TERMINAL = frozenset({"succeeded", "failed", "timed_out", "cancelled", "interrupted"})

    def __init__(self, database_path: str, *, authorize, confirm_process_stopped) -> None:
        if not callable(authorize):
            raise TypeError("trusted authorize callback is required")
        if not callable(confirm_process_stopped):
            raise TypeError("trusted process-stop verifier is required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize_callback = authorize
        self._confirm_process_stopped = confirm_process_stopped
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS bounded_process_executions (
                    execution_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    handler_id TEXT NOT NULL,
                    input_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    heartbeat_at TEXT,
                    finished_at TEXT,
                    result_sha256 TEXT,
                    failure_category TEXT NOT NULL DEFAULT 'none'
                )
            """)
            columns = {
                row[1] for row in db.execute(
                    "PRAGMA table_info(bounded_process_executions)"
                ).fetchall()
            }
            for column, declaration in (
                ("host_id", "TEXT"),
                ("boot_id", "TEXT"),
                ("pid", "INTEGER"),
                ("start_ticks", "INTEGER"),
                ("process_group_id", "INTEGER"),
                ("session_id", "INTEGER"),
            ):
                if column not in columns:
                    db.execute(
                        f"ALTER TABLE bounded_process_executions "
                        f"ADD COLUMN {column} {declaration}"
                    )

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_bounded_process_owner_created
                ON bounded_process_executions(owner_id, created_at DESC, execution_id DESC)
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_bounded_process_status_heartbeat
                ON bounded_process_executions(status, heartbeat_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS process_reconciliation_cursors (
                    owner_id TEXT PRIMARY KEY,
                    last_created_at TEXT NOT NULL,
                    last_execution_id TEXT NOT NULL
                )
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
    def _identity(value: str, name: str) -> str:
        if (not isinstance(value, str) or not value or value != value.strip()
                or len(value) > 200
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
            raise ValueError(f"{name} must be canonical bounded text")
        return value

    def _require_authorized(self, actor: str, action: str) -> None:
        try:
            allowed = self._authorize_callback(actor, action, "")
        except Exception:
            allowed = False
        if allowed is not True:
            raise ProcessExecutionDenied("process execution access is not authorized")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _digest(value: bytes, name: str) -> str:
        if not isinstance(value, bytes) or not value:
            raise ValueError(f"{name} must be non-empty bytes")
        return hashlib.sha256(value).hexdigest()

    def reserve(self, *, owner_id: str, execution_id: str, handler_id: str,
                input_bytes: bytes) -> str:
        owner = self._identity(owner_id, "owner_id")
        execution = self._identity(execution_id, "execution_id")
        handler = self._identity(handler_id, "handler_id")
        if len(execution) > 128 or len(handler) > 128:
            raise ValueError("execution and handler identifiers must be bounded")
        digest = self._digest(input_bytes, "input_bytes")
        self._require_authorized(owner, "agent:process:execute")
        now = self._now()
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT owner_id, handler_id, input_sha256, status "
                    "FROM bounded_process_executions WHERE execution_id=?",
                    (execution,),
                ).fetchone()
                if row:
                    if row[:3] != (owner, handler, digest):
                        raise ProcessExecutionConflict(
                            "execution identifier conflicts with immutable input"
                        )
                    if row[3] != "reserved":
                        raise ProcessExecutionConflict(
                            "execution identifier has already advanced beyond reservation"
                        )
                    return execution
                db.execute(
                    """INSERT INTO bounded_process_executions
                    (execution_id, owner_id, handler_id, input_sha256, status, created_at)
                    VALUES (?, ?, ?, ?, 'reserved', ?)""",
                    (execution, owner, handler, digest, now),
                )
            return execution
        except sqlite3.Error as exc:
            raise ProcessExecutionLedgerError("process execution could not be reserved") from exc

    def register_process_identity(self, *, owner_id: str, execution_id: str,
                                  identity) -> None:
        """Persist the host-captured child identity before releasing its start gate."""
        owner = self._identity(owner_id, "owner_id")
        execution = self._identity(execution_id, "execution_id")
        fields = ("host_id", "boot_id", "pid", "start_ticks",
                  "process_group_id", "session_id")
        try:
            values = tuple(getattr(identity, field) for field in fields)
        except Exception as exc:
            raise ValueError("a complete trusted process identity is required") from exc
        host_id, boot_id, pid, start_ticks, pgid, sid = values
        host = self._identity(host_id, "host_id")
        if (not isinstance(boot_id, str) or not boot_id or len(boot_id) > 64
                or any(ord(ch) < 33 or ord(ch) > 126 for ch in boot_id)):
            raise ValueError("boot_id must be bounded canonical text")
        if any(type(value) is not int or value <= 0
               for value in (pid, start_ticks, pgid, sid)):
            raise ValueError("process identity numeric fields must be positive integers")
        if pid != pgid or pid != sid:
            raise ValueError("process identity must bind a dedicated session")
        self._require_authorized(owner, "agent:process:execute")
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    """SELECT status, host_id, boot_id, pid, start_ticks,
                    process_group_id, session_id FROM bounded_process_executions
                    WHERE execution_id=? AND owner_id=?""",
                    (execution, owner),
                ).fetchone()
                if not row or row[0] != "reserved":
                    raise ProcessExecutionLedgerError(
                        "reserved process execution was not found"
                    )
                expected = (host, boot_id, pid, start_ticks, pgid, sid)
                existing = row[1:]
                if all(value is None for value in existing):
                    db.execute(
                        """UPDATE bounded_process_executions SET host_id=?, boot_id=?,
                        pid=?, start_ticks=?, process_group_id=?, session_id=?
                        WHERE execution_id=? AND owner_id=? AND status='reserved'
                        AND host_id IS NULL""",
                        (*expected, execution, owner),
                    )
                elif existing != expected:
                    raise ProcessExecutionConflict(
                        "process identity conflicts with immutable registration"
                    )
        except sqlite3.Error as exc:
            raise ProcessExecutionLedgerError(
                "process identity could not be registered"
            ) from exc

    def mark_running(self, *, owner_id: str, execution_id: str) -> None:
        owner = self._identity(owner_id, "owner_id")
        execution = self._identity(execution_id, "execution_id")
        self._require_authorized(owner, "agent:process:execute")
        now = self._now()
        try:
            with self._connect() as db:
                cursor = db.execute(
                    """UPDATE bounded_process_executions
                    SET status='running', started_at=COALESCE(started_at, ?), heartbeat_at=?
                    WHERE execution_id=? AND owner_id=? AND status='reserved'""",
                    (now, now, execution, owner),
                )
                if cursor.rowcount != 1:
                    row = db.execute(
                        "SELECT status FROM bounded_process_executions "
                        "WHERE execution_id=? AND owner_id=?",
                        (execution, owner),
                    ).fetchone()
                    if row and row[0] == "running":
                        return
                    raise ProcessExecutionLedgerError("reserved process execution was not found")
        except sqlite3.Error as exc:
            raise ProcessExecutionLedgerError("process execution could not start") from exc

    def heartbeat(self, *, owner_id: str, execution_id: str) -> None:
        owner = self._identity(owner_id, "owner_id")
        execution = self._identity(execution_id, "execution_id")
        self._require_authorized(owner, "agent:process:execute")
        try:
            with self._connect() as db:
                cursor = db.execute(
                    """UPDATE bounded_process_executions SET heartbeat_at=?
                    WHERE execution_id=? AND owner_id=? AND status='running'""",
                    (self._now(), execution, owner),
                )
                if cursor.rowcount != 1:
                    raise ProcessExecutionLedgerError(
                        "running process execution was not found"
                    )
        except sqlite3.Error as exc:
            raise ProcessExecutionLedgerError("process execution heartbeat failed") from exc

    def finish(self, *, owner_id: str, execution_id: str, status: str,
               result_bytes: bytes | None = None, failure_category: str = "none") -> None:
        owner = self._identity(owner_id, "owner_id")
        execution = self._identity(execution_id, "execution_id")
        if status not in self.TERMINAL:
            raise ValueError("invalid terminal process execution status")
        if failure_category not in {"none", "handler_failed", "deadline_exceeded",
                                    "cancelled", "child_exit", "parent_interrupted"}:
            raise ValueError("invalid process execution failure category")
        if status == "succeeded":
            if failure_category != "none":
                raise ValueError("successful execution cannot have a failure category")
            result_digest = self._digest(result_bytes, "result_bytes")
        else:
            if result_bytes is not None:
                raise ValueError("failed execution cannot store a result digest")
            if failure_category == "none":
                raise ValueError("failed execution requires a failure category")
            result_digest = None
        self._require_authorized(owner, "agent:process:execute")
        try:
            with self._connect() as db:
                cursor = db.execute(
                    """UPDATE bounded_process_executions
                    SET status=?, finished_at=?, result_sha256=?, failure_category=?
                    WHERE execution_id=? AND owner_id=? AND status='running'""",
                    (status, self._now(), result_digest, failure_category, execution, owner),
                )
                if cursor.rowcount != 1:
                    existing = db.execute(
                        """SELECT status, result_sha256, failure_category
                        FROM bounded_process_executions
                        WHERE execution_id=? AND owner_id=?""",
                        (execution, owner),
                    ).fetchone()
                    if existing == (status, result_digest, failure_category):
                        return
                    raise ProcessExecutionLedgerError(
                        "running process execution was not found or outcome conflicts"
                    )
        except sqlite3.Error as exc:
            raise ProcessExecutionLedgerError("process execution outcome could not be recorded") from exc

    def reconcile_abandoned(
        self, *, actor_id: str, older_than: str, limit: int = 100
    ) -> int:
        """Mark a bounded batch of old attempts interrupted; never infer success."""
        owner = self._identity(actor_id, "actor_id")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be from 1 to 500")
        if not isinstance(older_than, str) or not older_than:
            raise ValueError("older_than must be an ISO timestamp")
        try:
            cutoff = datetime.fromisoformat(older_than)
        except ValueError as exc:
            raise ValueError("older_than must be an ISO timestamp") from exc
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError("older_than must include a timezone")
        cutoff_text = cutoff.astimezone(timezone.utc).isoformat()
        self._require_authorized(owner, "agent:process:reconcile")
        try:
            # Never call an operator/host supervisor while holding a SQLite
            # transaction: process inspection may be slow or cross a service
            # boundary. Recheck the cutoff and status atomically afterwards so
            # a concurrent heartbeat cannot be overwritten by stale evidence.
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                cursor_row = db.execute(
                    """SELECT last_created_at, last_execution_id
                    FROM process_reconciliation_cursors WHERE owner_id=?""",
                    (owner,),
                ).fetchone()
                candidates = []
                if cursor_row:
                    candidates = db.execute(
                        """SELECT execution_id, status, created_at
                        FROM bounded_process_executions
                        WHERE owner_id=? AND status IN ('reserved', 'running')
                        AND COALESCE(heartbeat_at, created_at) < ?
                        AND (created_at > ? OR
                             (created_at = ? AND execution_id > ?))
                        ORDER BY created_at, execution_id LIMIT ?""",
                        (owner, cutoff_text, cursor_row[0], cursor_row[0],
                         cursor_row[1], limit),
                    ).fetchall()
                if len(candidates) < limit:
                    remaining = limit - len(candidates)
                    wrap = db.execute(
                        """SELECT execution_id, status, created_at
                        FROM bounded_process_executions
                        WHERE owner_id=? AND status IN ('reserved', 'running')
                        AND COALESCE(heartbeat_at, created_at) < ?
                        AND (? IS NULL OR created_at < ? OR
                             (created_at = ? AND execution_id <= ?))
                        ORDER BY created_at, execution_id LIMIT ?""",
                        (owner, cutoff_text,
                         cursor_row[0] if cursor_row else None,
                         cursor_row[0] if cursor_row else None,
                         cursor_row[0] if cursor_row else None,
                         cursor_row[1] if cursor_row else None, remaining),
                    ).fetchall()
                    seen = {row[0] for row in candidates}
                    candidates.extend(row for row in wrap if row[0] not in seen)
                if candidates:
                    last = candidates[-1]
                    db.execute(
                        """INSERT INTO process_reconciliation_cursors
                        (owner_id, last_created_at, last_execution_id)
                        VALUES (?, ?, ?)
                        ON CONFLICT(owner_id) DO UPDATE SET
                        last_created_at=excluded.last_created_at,
                        last_execution_id=excluded.last_execution_id""",
                        (owner, last[2], last[0]),
                    )
            reconciled = 0
            for execution_id, prior_status, _created_at in candidates:
                try:
                    stopped = self._confirm_process_stopped(owner, execution_id)
                except Exception:
                    stopped = False
                if stopped is not True:
                    continue
                with self._connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    cursor = db.execute(
                        """UPDATE bounded_process_executions
                        SET status='interrupted', finished_at=?,
                            failure_category='parent_interrupted'
                        WHERE execution_id=? AND owner_id=? AND status=?
                        AND COALESCE(heartbeat_at, created_at) < ?""",
                        (self._now(), execution_id, owner, prior_status, cutoff_text),
                    )
                    reconciled += cursor.rowcount
            return reconciled
        except sqlite3.Error as exc:
            raise ProcessExecutionLedgerError("abandoned executions could not be reconciled") from exc

    def get_process_identity_for_reconciliation(
        self, *, actor_id: str, execution_id: str
    ):
        """Return internal host identity only to an authorized reconciler."""
        owner = self._identity(actor_id, "actor_id")
        execution = self._identity(execution_id, "execution_id")
        self._require_authorized(owner, "agent:process:reconcile")
        try:
            with self._connect() as db:
                row = db.execute(
                    """SELECT host_id, boot_id, pid, start_ticks,
                    process_group_id, session_id
                    FROM bounded_process_executions
                    WHERE owner_id=? AND execution_id=?""",
                    (owner, execution),
                ).fetchone()
        except sqlite3.Error as exc:
            raise ProcessExecutionLedgerError(
                "process identity could not be read for reconciliation"
            ) from exc
        if not row or any(value is None for value in row):
            return None
        from automation.process_identity import ProcessIdentity
        try:
            return ProcessIdentity(
                host_id=row[0], boot_id=row[1], pid=row[2], start_ticks=row[3],
                process_group_id=row[4], session_id=row[5],
            )
        except (TypeError, ValueError):
            return None

    def list_for_owner(self, *, actor_id: str, limit: int = 50) -> tuple[dict, ...]:
        owner = self._identity(actor_id, "actor_id")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        self._require_authorized(owner, "agent:process:observe")
        try:
            with self._connect() as db:
                rows = db.execute(
                    """SELECT execution_id, handler_id, input_sha256, status, created_at,
                    started_at, heartbeat_at, finished_at, result_sha256, failure_category
                    FROM bounded_process_executions WHERE owner_id=?
                    ORDER BY created_at DESC, execution_id DESC LIMIT ?""",
                    (owner, limit),
                ).fetchall()
        except sqlite3.Error as exc:
            raise ProcessExecutionLedgerError("process executions could not be read") from exc
        fields = ("execution_id", "handler_id", "input_sha256", "status", "created_at",
                  "started_at", "heartbeat_at", "finished_at", "result_sha256", "failure_category")
        return tuple(dict(zip(fields, row)) for row in rows)
