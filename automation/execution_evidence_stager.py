"""Durable staging for execution output across task/evidence handoff failures.

Staged bytes are immutable, owner/task-bound, and readable only after the
authoritative workflow task reaches succeeded. This module never executes work.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import sqlite3

from core.sqlite_file_security import prepare_private_sqlite_path

_MAX_BYTES = 2 * 1024 * 1024


class StagedEvidenceError(RuntimeError):
    """Base error for durable execution-output staging."""


class StagedEvidenceDenied(StagedEvidenceError):
    """Raised when task ownership, state, or authorization is not valid."""


class StagedEvidenceConflict(StagedEvidenceError):
    """Raised when an immutable staged artifact is replayed with new bytes."""


@dataclass(frozen=True, slots=True)
class StagedExecutionEvidence:
    owner_id: str
    task_id: str
    content: bytes
    sha256: str
    size_bytes: int
    created_at: str


class ExecutionEvidenceStager:
    """Persist bounded output in the workflow database before terminal success."""

    def __init__(self, workflow_store, *, authorize, task_state) -> None:
        path = getattr(workflow_store, "database_path", None)
        if not isinstance(path, str) or not path:
            raise TypeError("workflow_store must expose its durable database_path")
        if not callable(authorize) or not callable(task_state):
            raise TypeError("trusted authorize and task_state callbacks are required")
        self.database_path = prepare_private_sqlite_path(path)
        self._authorize = authorize
        self._task_state = task_state
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS execution_evidence_staging (
                    owner_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    content BLOB NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, task_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS execution_evidence_recovery_cursors (
                    owner_id TEXT PRIMARY KEY,
                    last_created_at TEXT NOT NULL,
                    last_task_id TEXT NOT NULL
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
    def _identity(value: str, field: str) -> str:
        if (not isinstance(value, str) or not value.strip() or len(value) > 200
                or "\x00" in value):
            raise ValueError(f"{field} must be bounded non-empty text")
        return value.strip()

    def _allowed(self, actor: str, action: str, task_id: str) -> bool:
        try:
            return self._authorize(actor, action, task_id) is True
        except Exception:
            return False

    def stage(self, *, owner_id: str, task_id: str, content: bytes) -> StagedExecutionEvidence:
        owner = self._identity(owner_id, "owner_id")
        task = self._identity(task_id, "task_id")
        if not self._allowed(owner, "agent:evidence:stage", task):
            raise StagedEvidenceDenied("execution evidence staging is not authorized")
        if not isinstance(content, bytes) or not content or len(content) > _MAX_BYTES:
            raise ValueError("staged output must be non-empty bytes within the 2 MiB limit")
        if self._task_state(owner, task) != "running":
            raise StagedEvidenceDenied("output may only be staged for the owner's running task")
        digest = hashlib.sha256(content).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT content, sha256, size_bytes, created_at "
                    "FROM execution_evidence_staging WHERE owner_id=? AND task_id=?",
                    (owner, task),
                ).fetchone()
                if row is not None:
                    if row[1] != digest or bytes(row[0]) != content:
                        raise StagedEvidenceConflict("task already has different staged output")
                    return StagedExecutionEvidence(owner, task, bytes(row[0]), row[1], row[2], row[3])
                db.execute(
                    "INSERT INTO execution_evidence_staging VALUES (?, ?, ?, ?, ?, ?)",
                    (owner, task, sqlite3.Binary(content), digest, len(content), now),
                )
        except sqlite3.Error as exc:
            raise StagedEvidenceError("execution output could not be staged durably") from exc
        return StagedExecutionEvidence(owner, task, content, digest, len(content), now)

    def list_recoverable_tasks(self, *, actor_id: str, limit: int = 50,
                               scan_limit: int = 1000) -> tuple[str, ...]:
        """List succeeded staged tasks using a durable per-owner rotating scan.

        The cursor advances across non-recoverable rows, preventing a bounded
        scan from starving newer tasks behind old failed or abandoned records.
        """
        actor = self._identity(actor_id, "actor_id")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100")
        if type(scan_limit) is not int or not 1 <= scan_limit <= 5000:
            raise ValueError("scan_limit must be an integer from 1 to 5000")
        if not self._allowed(actor, "agent:evidence:recover:list", ""):
            raise StagedEvidenceDenied("staged execution evidence listing is not authorized")

        recoverable: list[str] = []
        with self._connect() as db:
            # Serialize cursor read/advance so overlapping scheduler cycles for
            # the same owner cannot continually reset or skip the scan position.
            db.execute("BEGIN IMMEDIATE")
            cursor_row = db.execute(
                "SELECT last_created_at, last_task_id "
                "FROM execution_evidence_recovery_cursors WHERE owner_id=?",
                (actor,),
            ).fetchone()
            cursor = (cursor_row[0], cursor_row[1]) if cursor_row else None
            rows = []
            if cursor is not None:
                rows = db.execute(
                    "SELECT task_id, created_at FROM execution_evidence_staging "
                    "WHERE owner_id=? AND (created_at, task_id) > (?, ?) "
                    "ORDER BY created_at, task_id LIMIT ?",
                    (actor, cursor[0], cursor[1], scan_limit),
                ).fetchall()
            if len(rows) < scan_limit:
                remaining = scan_limit - len(rows)
                if cursor is None:
                    wrapped = db.execute(
                        "SELECT task_id, created_at FROM execution_evidence_staging "
                        "WHERE owner_id=? ORDER BY created_at, task_id LIMIT ?",
                        (actor, remaining),
                    ).fetchall()
                else:
                    wrapped = db.execute(
                        "SELECT task_id, created_at FROM execution_evidence_staging "
                        "WHERE owner_id=? AND (created_at, task_id) <= (?, ?) "
                        "ORDER BY created_at, task_id LIMIT ?",
                        (actor, cursor[0], cursor[1], remaining),
                    ).fetchall()
                rows.extend(wrapped)

            last_scanned = None
            for row in rows:
                task_id, created_at = row[0], row[1]
                last_scanned = (created_at, task_id)
                try:
                    state = self._task_state(actor, task_id)
                except Exception:
                    state = "unavailable"
                if state == "succeeded":
                    recoverable.append(task_id)
                    if len(recoverable) >= limit:
                        break

            if last_scanned is not None:
                db.execute(
                    "INSERT INTO execution_evidence_recovery_cursors "
                    "(owner_id, last_created_at, last_task_id) VALUES (?, ?, ?) "
                    "ON CONFLICT(owner_id) DO UPDATE SET "
                    "last_created_at=excluded.last_created_at, "
                    "last_task_id=excluded.last_task_id",
                    (actor, last_scanned[0], last_scanned[1]),
                )
        return tuple(recoverable)

    def get_for_succeeded_task(self, *, actor_id: str, task_id: str) -> StagedExecutionEvidence:
        actor = self._identity(actor_id, "actor_id")
        task = self._identity(task_id, "task_id")
        if not self._allowed(actor, "agent:evidence:recover", task):
            raise StagedEvidenceDenied("staged execution evidence recovery is not authorized")
        if self._task_state(actor, task) != "succeeded":
            raise StagedEvidenceDenied("staged output is available only after authoritative task success")
        with self._connect() as db:
            row = db.execute(
                "SELECT content, sha256, size_bytes, created_at "
                "FROM execution_evidence_staging WHERE owner_id=? AND task_id=?",
                (actor, task),
            ).fetchone()
        if row is None:
            raise StagedEvidenceDenied("staged execution output is unavailable")
        payload = bytes(row[0])
        digest = hashlib.sha256(payload).hexdigest()
        if digest != row[1] or len(payload) != row[2] or not payload:
            raise StagedEvidenceError("staged execution output failed its integrity check")
        return StagedExecutionEvidence(actor, task, payload, digest, len(payload), row[3])
