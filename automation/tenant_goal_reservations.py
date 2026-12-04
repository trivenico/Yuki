""""Durable tenant-scoped reservations for natural-language goal planning."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
import sqlite3
from pathlib import Path
from typing import Callable

from automation.task_ownership import TaskOwnerContext
from core.sqlite_file_security import prepare_private_sqlite_path
from automation.workflow_store import WorkflowConflict


class GoalSubmissionInProgress(RuntimeError):
    """Another caller currently owns this tenant-scoped goal reservation."""


class GoalSubmissionReservationError(ValueError):
    """Invalid, unauthorized, or stale goal reservation operation."""


@dataclass(frozen=True, slots=True)
class GoalSubmissionReservation:
    acquired: bool
    token: str | None
    plan_id: str | None
    attempt: int


class TenantGoalReservationStore:
    """Serialize first-time planner calls without holding a DB lock during inference.

    A crashed reservation is deliberately not stolen automatically. Operators can
    inspect the durable row and explicitly recover it; automatic lease takeover
    could cause concurrent expensive planner calls. Plan creation remains the
    final idempotency boundary in TenantAgentPlanStore.
    """

    def __init__(self, database_path: str | Path, *, authorize: Callable[[str, str, str], bool]) -> None:
        if not callable(authorize):
            raise TypeError("trusted authorization callback is required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.authorize = authorize
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tenant_goal_reservations (
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    goal_digest TEXT NOT NULL CHECK(length(goal_digest)=64),
                    token_digest TEXT NOT NULL CHECK(length(token_digest)=64),
                    status TEXT NOT NULL CHECK(status IN ('reserved','completed','released')),
                    plan_id TEXT,
                    attempt INTEGER NOT NULL CHECK(attempt >= 1),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(tenant_id, owner_principal_id, idempotency_key)
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_goal_reservation_identity_immutable
                BEFORE UPDATE OF tenant_id, owner_principal_id, idempotency_key, goal_digest, attempt, created_at
                ON tenant_goal_reservations
                BEGIN SELECT RAISE(ABORT, 'goal reservation identity is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_goal_reservation_terminal
                BEFORE UPDATE ON tenant_goal_reservations
                WHEN OLD.status='completed' OR (OLD.status='released' AND NEW.status!='reserved')
                BEGIN SELECT RAISE(ABORT, 'goal reservation is terminal'); END;
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _authorize(self, owner: TaskOwnerContext, actor_id: str) -> None:
        if type(owner) is not TaskOwnerContext or not isinstance(actor_id, str) or not actor_id:
            raise GoalSubmissionReservationError("trusted owner and actor are required")
        try:
            allowed = self.authorize(actor_id, "agent:plan", owner.tenant_id)
        except Exception as exc:
            raise PermissionError("goal reservation authorization failed") from exc
        if allowed is not True:
            raise PermissionError("goal reservation is not authorized")

    def reserve(self, *, owner: TaskOwnerContext, actor_id: str, idempotency_key: str, goal_digest: str) -> GoalSubmissionReservation:
        self._authorize(owner, actor_id)
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 256 or "\x00" in idempotency_key:
            raise GoalSubmissionReservationError("idempotency key is invalid")
        if not isinstance(goal_digest, str) or len(goal_digest) != 64 or any(c not in "0123456789abcdef" for c in goal_digest):
            raise GoalSubmissionReservationError("goal digest must be lowercase SHA-256")
        token = secrets.token_urlsafe(32)
        token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM tenant_goal_reservations WHERE tenant_id=? AND owner_principal_id=? AND idempotency_key=?",
                (owner.tenant_id, owner.principal_id, idempotency_key),
            ).fetchone()
            if row is not None:
                if row["goal_digest"] != goal_digest:
                    db.rollback()
                    raise WorkflowConflict("idempotency key is already bound to a different goal")
                if row["status"] == "completed":
                    db.commit()
                    return GoalSubmissionReservation(False, None, row["plan_id"], row["attempt"])
                if row["status"] == "reserved":
                    db.rollback()
                    raise GoalSubmissionInProgress("goal submission is already being planned")
                attempt = int(row["attempt"]) + 1
                db.execute(
                    "UPDATE tenant_goal_reservations SET token_digest=?, status='reserved', plan_id=NULL, attempt=?, updated_at=? WHERE tenant_id=? AND owner_principal_id=? AND idempotency_key=? AND status='released'",
                    (token_digest, attempt, now, owner.tenant_id, owner.principal_id, idempotency_key),
                )
            else:
                attempt = 1
                db.execute(
                    "INSERT INTO tenant_goal_reservations(tenant_id,owner_principal_id,idempotency_key,goal_digest,token_digest,status,plan_id,attempt,created_at,updated_at) VALUES(?,?,?,?,?,'reserved',NULL,?,?,?)",
                    (owner.tenant_id, owner.principal_id, idempotency_key, goal_digest, token_digest, attempt, now, now),
                )
            db.commit()
        return GoalSubmissionReservation(True, token, None, attempt)

    def complete(self, *, owner: TaskOwnerContext, actor_id: str, idempotency_key: str, token: str, plan_id: str) -> None:
        self._authorize(owner, actor_id)
        if not isinstance(token, str) or not token or not isinstance(plan_id, str) or not plan_id:
            raise GoalSubmissionReservationError("reservation token and plan ID are required")
        token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE tenant_goal_reservations SET status='completed', plan_id=?, updated_at=? WHERE tenant_id=? AND owner_principal_id=? AND idempotency_key=? AND token_digest=? AND status='reserved'",
                (plan_id, now, owner.tenant_id, owner.principal_id, idempotency_key, token_digest),
            )
            if cursor.rowcount != 1:
                db.rollback()
                raise GoalSubmissionReservationError("reservation is stale or not owned by this caller")
            db.commit()

    def release(self, *, owner: TaskOwnerContext, actor_id: str, idempotency_key: str, token: str) -> None:
        """Release only the caller's reservation after a known failed attempt."""
        self._authorize(owner, actor_id)
        if not isinstance(token, str) or not token:
            raise GoalSubmissionReservationError("reservation token is required")
        token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE tenant_goal_reservations SET status='released', updated_at=? WHERE tenant_id=? AND owner_principal_id=? AND idempotency_key=? AND token_digest=? AND status='reserved'",
                (now, owner.tenant_id, owner.principal_id, idempotency_key, token_digest),
            )
            if cursor.rowcount != 1:
                db.rollback()
                raise GoalSubmissionReservationError("reservation is stale or not owned by this caller")
            db.commit()
