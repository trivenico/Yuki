"""Durable, policy-bounded task storage for Yuki's agent runtime.

This module schedules metadata only. It does not execute model prompts, tools, or
arbitrary code. A separate worker must explicitly claim a task and enforce its
own tool permissions and sandbox boundaries.
"""
from __future__ import annotations

import json
import re
import secrets
import sqlite3
import hashlib
import hmac
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.tool_execution_ledger import SQLiteToolExecutionLedger


STATUSES = frozenset({"queued", "running", "succeeded", "failed", "cancelled"})
TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
MAX_TASK_RESULT_BYTES = 1_000_000


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime | None = None) -> str:
    value = value or _now()
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _parse_aware_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _lease_expired(value: Any, now: str | datetime) -> bool:
    """Fail closed for missing, malformed, or timezone-naive persisted leases."""
    expiry = _parse_aware_timestamp(value)
    if expiry is None:
        return True
    try:
        current = now if isinstance(now, datetime) else datetime.fromisoformat(now)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("lease comparison clock must be a valid timestamp")
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("lease comparison clock must be timezone-aware")
    return expiry <= current.astimezone(timezone.utc)


def _positive_int(value: int, field: str, *, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > maximum:
        raise ValueError(f"{field} must be an integer between 1 and {maximum}")
    return value


class TaskStore:
    """SQLite-backed task queue with leases, approvals, budgets and an event ledger."""

    def __init__(self, database: str | Path, *, busy_timeout_ms: int = 5000):
        raw_database = str(database)
        if not raw_database.strip():
            raise ValueError("database path must be non-empty")
        if raw_database == ":memory:":
            raise ValueError("TaskStore requires a persistent database path, not :memory:")
        self.database = str(Path(raw_database).expanduser().resolve())
        self.busy_timeout_ms = _positive_int(busy_timeout_ms, "busy_timeout_ms", maximum=120000)
        Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(self.database, timeout=self.busy_timeout_ms / 1000)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
        return connection

    @contextmanager
    def _session(self):
        db = self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    def _initialize(self):
        with self._session() as db:
            # Rollback journal is more portable for a single-host SQLite queue,
            # especially on Windows where WAL sidecar handles can impede temp cleanup.
            db.execute("PRAGMA journal_mode = DELETE")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS agent_tasks (
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE,
                    task_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('queued','running','succeeded','failed','cancelled')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    deadline_at TEXT,
                    max_attempts INTEGER NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    budget_tokens INTEGER,
                    budget_seconds INTEGER,
                    approval_required INTEGER NOT NULL DEFAULT 0,
                    approved INTEGER NOT NULL DEFAULT 0,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    awaiting_tool_approval INTEGER NOT NULL DEFAULT 0,
                    owner_hash TEXT,
                    session_hash TEXT,
                    worker_id TEXT,
                    lease_expires_at TEXT,
                    result_json TEXT,
                    error TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_agent_tasks_claim
                    ON agent_tasks(status, approved, created_at);
                CREATE TABLE IF NOT EXISTS agent_task_tool_approvals (
                    task_id TEXT PRIMARY KEY REFERENCES agent_tasks(id),
                    status TEXT NOT NULL CHECK(status IN ('pending','approved','denied','expired')),
                    action_json TEXT NOT NULL,
                    action_digest TEXT NOT NULL,
                    owner_hash TEXT NOT NULL,
                    session_hash TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    claimed_by TEXT,
                    claimed_at TEXT,
                    completed_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_task_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL REFERENCES agent_tasks(id),
                    at TEXT NOT NULL,
                    event TEXT NOT NULL,
                    details_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_task_checkpoints (
                    task_id TEXT PRIMARY KEY REFERENCES agent_tasks(id),
                    version INTEGER NOT NULL CHECK(version > 0),
                    checkpoint_json TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_task_event_chain_state (
                    task_id TEXT PRIMARY KEY REFERENCES agent_tasks(id),
                    chain_version INTEGER NOT NULL,
                    event_count INTEGER NOT NULL,
                    head_hash TEXT NOT NULL,
                    integrity_status TEXT NOT NULL CHECK(integrity_status IN ('verified','legacy_unverified'))
                );
                CREATE TABLE IF NOT EXISTS agent_task_event_anchor_outbox (
                    event_sequence INTEGER PRIMARY KEY REFERENCES agent_task_events(sequence),
                    task_id TEXT NOT NULL REFERENCES agent_tasks(id),
                    chain_version INTEGER NOT NULL CHECK(chain_version = 1),
                    previous_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','blocked_legacy','archived')),
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                    created_at TEXT NOT NULL,
                    archived_at TEXT,
                    receipt_json TEXT,
                    claim_token TEXT,
                    claim_expires_at TEXT,
                    next_attempt_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_task_event_anchor_pending
                    ON agent_task_event_anchor_outbox(status, event_sequence);
            """)
            event_columns = {row[1] for row in db.execute("PRAGMA table_info(agent_task_events)")}
            for column, declaration in (
                ("chain_version", "INTEGER"),
                ("previous_hash", "TEXT"),
                ("event_hash", "TEXT"),
            ):
                if column not in event_columns:
                    db.execute(f"ALTER TABLE agent_task_events ADD COLUMN {column} {declaration}")
            # Legacy rows are deterministically chained for post-migration
            # corruption detection, but remain explicitly untrusted: a local
            # migration cannot prove their pre-migration authenticity.
            legacy_tasks = db.execute(
                "SELECT DISTINCT task_id FROM agent_task_events "
                "WHERE task_id NOT IN (SELECT task_id FROM agent_task_event_chain_state)"
            ).fetchall()
            for legacy_task in legacy_tasks:
                task_id = legacy_task["task_id"]
                previous_hash = "0" * 64
                event_rows = db.execute(
                    "SELECT sequence,task_id,at,event,details_json FROM agent_task_events "
                    "WHERE task_id=? ORDER BY sequence", (task_id,),
                ).fetchall()
                for event_row in event_rows:
                    event_hash = self._calculate_event_hash(
                        event_row["sequence"], task_id, event_row["at"],
                        event_row["event"], event_row["details_json"], previous_hash,
                    )
                    db.execute(
                        "UPDATE agent_task_events SET chain_version=1,previous_hash=?,event_hash=? "
                        "WHERE sequence=?",
                        (previous_hash, event_hash, event_row["sequence"]),
                    )
                    previous_hash = event_hash
                db.execute(
                    "INSERT INTO agent_task_event_chain_state"
                    "(task_id,chain_version,event_count,head_hash,integrity_status) "
                    "VALUES(?,1,?,?, 'legacy_unverified')",
                    (task_id, len(event_rows), previous_hash),
                )
            outbox_columns = {
                row[1] for row in db.execute("PRAGMA table_info(agent_task_event_anchor_outbox)")
            }
            if "receipt_json" not in outbox_columns:
                db.execute("ALTER TABLE agent_task_event_anchor_outbox ADD COLUMN receipt_json TEXT")
            if "claim_token" not in outbox_columns:
                db.execute("ALTER TABLE agent_task_event_anchor_outbox ADD COLUMN claim_token TEXT")
            if "claim_expires_at" not in outbox_columns:
                db.execute("ALTER TABLE agent_task_event_anchor_outbox ADD COLUMN claim_expires_at TEXT")
            if "next_attempt_at" not in outbox_columns:
                db.execute("ALTER TABLE agent_task_event_anchor_outbox ADD COLUMN next_attempt_at TEXT")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_task_event_anchor_claim "
                "ON agent_task_event_anchor_outbox(status,claim_expires_at,next_attempt_at,event_sequence)"
            )
            # Durable archive work is recorded independently from the event
            # append path. Legacy chains remain blocked until an operator-approved
            # trust transition; verified historical rows are safely backfilled.
            db.execute("""
                UPDATE agent_task_event_anchor_outbox
                SET status='blocked_legacy'
                WHERE status='pending' AND task_id IN (
                    SELECT task_id FROM agent_task_event_chain_state
                    WHERE integrity_status='legacy_unverified'
                )
            """)
            db.execute("""
                INSERT OR IGNORE INTO agent_task_event_anchor_outbox
                    (event_sequence,task_id,chain_version,previous_hash,event_hash,status,created_at)
                SELECT e.sequence,e.task_id,e.chain_version,e.previous_hash,e.event_hash,
                       CASE WHEN s.integrity_status='verified' THEN 'pending' ELSE 'blocked_legacy' END,
                       e.at
                FROM agent_task_events e
                JOIN agent_task_event_chain_state s ON s.task_id=e.task_id
            """)
            approval_columns = {row[1] for row in db.execute("PRAGMA table_info(agent_task_tool_approvals)")}
            if "claimed_by" not in approval_columns:
                db.execute("ALTER TABLE agent_task_tool_approvals ADD COLUMN claimed_by TEXT")
            if "claimed_at" not in approval_columns:
                db.execute("ALTER TABLE agent_task_tool_approvals ADD COLUMN claimed_at TEXT")
            if "completed_at" not in approval_columns:
                db.execute("ALTER TABLE agent_task_tool_approvals ADD COLUMN completed_at TEXT")
            columns = {row[1] for row in db.execute("PRAGMA table_info(agent_tasks)")}
            if "cancel_requested" not in columns:
                db.execute("ALTER TABLE agent_tasks ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
            if "awaiting_tool_approval" not in columns:
                db.execute("ALTER TABLE agent_tasks ADD COLUMN awaiting_tool_approval INTEGER NOT NULL DEFAULT 0")
            if "owner_hash" not in columns:
                db.execute("ALTER TABLE agent_tasks ADD COLUMN owner_hash TEXT")
            if "session_hash" not in columns:
                db.execute("ALTER TABLE agent_tasks ADD COLUMN session_hash TEXT")

    @staticmethod
    def _calculate_event_hash(sequence, task_id, at, event, details_json, previous_hash):
        envelope = {
            "chain_version": 1,
            "sequence": sequence,
            "task_id": task_id,
            "at": at,
            "event": event,
            "details_json": details_json,
            "previous_hash": previous_hash,
        }
        canonical = json.dumps(
            envelope, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        ).encode("utf-8", errors="strict")
        return hashlib.sha256(b"YUKI_TASK_EVENT_V1\\0" + canonical).hexdigest()

    @classmethod
    def _event(cls, db, task_id: str, event: str, details: dict[str, Any] | None = None):
        """Append a bounded event and its per-task integrity link atomically."""
        if not db.in_transaction:
            raise RuntimeError("task event append requires an active write transaction")
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 160:
            raise ValueError("event task_id is invalid")
        if not isinstance(event, str) or not event.strip() or len(event) > 100:
            raise ValueError("event name is invalid")
        if details is None:
            details = {}
        if not isinstance(details, dict):
            raise TypeError("event details must be a JSON object")
        try:
            encoded = json.dumps(
                details, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
            encoded_bytes = encoded.encode("utf-8", errors="strict")
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise ValueError("event details must be finite strict UTF-8 JSON") from exc
        if len(encoded_bytes) > 4096:
            raise ValueError("event details exceed the durable event limit")
        # Never extend a chain from an unverified head. This check runs in
        # the caller's write transaction, so the verified head and append are
        # protected by the same SQLite transaction boundary.
        cls._verify_event_chain(db, task_id)
        state = db.execute(
            "SELECT chain_version,event_count,head_hash,integrity_status "
            "FROM agent_task_event_chain_state WHERE task_id=?", (task_id,),
        ).fetchone()
        if state is None:
            existing = db.execute(
                "SELECT 1 FROM agent_task_events WHERE task_id=? LIMIT 1", (task_id,),
            ).fetchone()
            if existing is not None:
                raise ValueError("task event chain state is missing")
            previous_hash = "0" * 64
            chain_status = "verified"
            event_count = 0
        else:
            if state["chain_version"] != 1:
                raise ValueError("unsupported task event chain version")
            previous_hash = state["head_hash"]
            chain_status = state["integrity_status"]
            event_count = state["event_count"]
        at = _stamp()
        cursor = db.execute(
            "INSERT INTO agent_task_events(task_id,at,event,details_json,chain_version,previous_hash,event_hash) "
            "VALUES(?,?,?,?,1,?,?)",
            (task_id, at, event, encoded, previous_hash, "0" * 64),
        )
        sequence = cursor.lastrowid
        event_hash = cls._calculate_event_hash(
            sequence, task_id, at, event, encoded, previous_hash,
        )
        db.execute(
            "UPDATE agent_task_events SET event_hash=? WHERE sequence=?",
            (event_hash, sequence),
        )
        # The outbox insert shares this transaction with the event and
        # chain-head update: no committed event can lose its anchor work item.
        db.execute(
            "INSERT INTO agent_task_event_anchor_outbox"
            "(event_sequence,task_id,chain_version,previous_hash,event_hash,status,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (sequence, task_id, 1, previous_hash, event_hash,
             "pending" if chain_status == "verified" else "blocked_legacy", at),
        )
        db.execute(
            "INSERT INTO agent_task_event_chain_state"
            "(task_id,chain_version,event_count,head_hash,integrity_status) VALUES(?,1,?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET event_count=excluded.event_count,"
            "head_hash=excluded.head_hash,integrity_status=excluded.integrity_status",
            (task_id, event_count + 1, event_hash, chain_status),
        )

    @classmethod
    def _verify_event_chain(cls, db, task_id: str):
        state = db.execute(
            "SELECT chain_version,event_count,head_hash,integrity_status "
            "FROM agent_task_event_chain_state WHERE task_id=?", (task_id,),
        ).fetchone()
        rows = db.execute(
            "SELECT sequence,task_id,at,event,details_json,chain_version,previous_hash,event_hash "
            "FROM agent_task_events WHERE task_id=? ORDER BY sequence", (task_id,),
        ).fetchall()
        if not rows:
            if state is None:
                return {"valid": True, "integrity_status": "verified", "event_count": 0}
            if (state["chain_version"] != 1
                    or type(state["event_count"]) is not int
                    or state["event_count"] != 0):
                raise ValueError("task event chain count or version mismatch")
            if (not isinstance(state["head_hash"], str)
                    or re.fullmatch(r"[0-9a-f]{64}", state["head_hash"]) is None
                    or not hmac.compare_digest(state["head_hash"], "0" * 64)):
                raise ValueError("task event chain head mismatch")
            if state["integrity_status"] not in {"verified", "legacy_unverified"}:
                raise ValueError("task event chain integrity status is invalid")
            return {
                "valid": True,
                "integrity_status": state["integrity_status"],
                "event_count": 0,
                "head_hash": state["head_hash"],
            }
        if state is None or state["chain_version"] != 1:
            raise ValueError("task event chain state is missing or unsupported")
        if (type(state["event_count"]) is not int or state["event_count"] < 0
                or not isinstance(state["head_hash"], str)
                or re.fullmatch(r"[0-9a-f]{64}", state["head_hash"]) is None):
            raise ValueError("task event chain state metadata is malformed")
        if state["integrity_status"] not in {"verified", "legacy_unverified"}:
            raise ValueError("task event chain integrity status is invalid")
        previous_hash = "0" * 64
        previous_sequence = 0
        for row in rows:
            # sequence is a database-wide AUTOINCREMENT key, not a per-task
            # counter: gaps between this task's events are expected.
            if (row["chain_version"] != 1
                    or row["previous_hash"] != previous_hash
                    or type(row["sequence"]) is not int
                    or row["sequence"] <= previous_sequence):
                raise ValueError("task event chain link is invalid")
            expected_hash = cls._calculate_event_hash(
                row["sequence"], row["task_id"], row["at"],
                row["event"], row["details_json"], previous_hash,
            )
            if not isinstance(row["event_hash"], str) or not hmac.compare_digest(
                row["event_hash"], expected_hash
            ):
                raise ValueError("task event chain digest mismatch")
            previous_hash = expected_hash
            previous_sequence = row["sequence"]
        if (state["event_count"] != len(rows)
                or not hmac.compare_digest(state["head_hash"], previous_hash)):
            raise ValueError("task event chain head or count mismatch")
        return {
            "valid": True,
            "integrity_status": state["integrity_status"],
            "event_count": len(rows),
            "head_hash": previous_hash,
        }

    @staticmethod
    def _decode(row, *, include_memory_scope: bool = False):
        if row is None:
            return None
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        result_json = item.pop("result_json")
        item["result"] = json.loads(result_json) if result_json is not None else None
        item["approval_required"] = bool(item["approval_required"])
        item["approved"] = bool(item["approved"])
        item["cancel_requested"] = bool(item.get("cancel_requested", 0))
        item["awaiting_tool_approval"] = bool(item.get("awaiting_tool_approval", 0))
        owner_hash = item.pop("owner_hash", None)
        session_hash = item.pop("session_hash", None)
        if include_memory_scope:
            # Opaque, one-way identity scopes are returned only to claimed workers.
            item["memory_owner_scope"] = owner_hash
            item["memory_conversation_scope"] = session_hash
        return item

    def submit(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        deadline_seconds: int | None = None,
        max_attempts: int = 3,
        budget_tokens: int | None = None,
        budget_seconds: int | None = None,
        approval_required: bool = True,
        owner_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(task_type, str) or not task_type.strip() or len(task_type.strip()) > 120:
            raise ValueError("task_type must be non-empty text of at most 120 characters")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a JSON object")
        if not isinstance(approval_required, bool):
            raise TypeError("approval_required must be a boolean")
        if (owner_id is None) != (session_id is None):
            raise ValueError("owner_id and session_id must be provided together")
        owner_hash, session_hash = (
            self._approval_identity(owner_id, session_id) if owner_id is not None else (None, None)
        )
        max_attempts = _positive_int(max_attempts, "max_attempts", maximum=20)
        if deadline_seconds is not None:
            deadline_seconds = _positive_int(deadline_seconds, "deadline_seconds", maximum=604800)
        if budget_tokens is not None:
            budget_tokens = _positive_int(budget_tokens, "budget_tokens", maximum=100000000)
        if budget_seconds is not None:
            budget_seconds = _positive_int(budget_seconds, "budget_seconds", maximum=604800)
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200
        ):
            raise ValueError("idempotency_key must be non-empty text of at most 200 characters")
        try:
            payload_json = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True)
        except (TypeError, ValueError) as exc:
            raise ValueError("payload must contain only finite JSON-compatible values") from exc

        now = _now()
        created = _stamp(now)
        deadline = _stamp(now + timedelta(seconds=deadline_seconds)) if deadline_seconds else None
        task_id = str(uuid.uuid4())
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            if idempotency_key is not None:
                existing = db.execute(
                    "SELECT * FROM agent_tasks WHERE idempotency_key=?", (idempotency_key,)
                ).fetchone()
                if existing:
                    if existing["owner_hash"] != owner_hash or existing["session_hash"] != session_hash:
                        raise ValueError("idempotency_key is already bound to another task identity")
                    self._verify_event_chain(db, existing["id"])
                    return self._decode(existing)
            db.execute("""
                INSERT INTO agent_tasks(
                    id,idempotency_key,task_type,payload_json,status,created_at,updated_at,
                    deadline_at,max_attempts,budget_tokens,budget_seconds,approval_required,approved,
                    owner_hash,session_hash
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                task_id, idempotency_key, task_type.strip(), payload_json, "queued",
                created, created, deadline, max_attempts, budget_tokens, budget_seconds,
                int(approval_required), int(not approval_required), owner_hash, session_hash,
            ))
            self._event(db, task_id, "submitted", {
                "approval_required": approval_required, "max_attempts": max_attempts,
            })
            return self._decode(db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone())

    def approve(self, task_id: str, *, approved_by: str) -> dict[str, Any]:
        if not isinstance(approved_by, str) or not approved_by.strip() or len(approved_by) > 200:
            raise ValueError("approved_by must be non-empty text of at most 200 characters")
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if row["status"] != "queued":
                raise ValueError("only queued tasks can be approved")
            db.execute("UPDATE agent_tasks SET approved=1,updated_at=? WHERE id=?", (_stamp(), task_id))
            self._event(db, task_id, "approved", {"approved_by": approved_by.strip()})
            return self._decode(db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone())

    def approve_owner_task(
        self, task_id: str, *, owner_id: str, session_id: str,
        task_type: str | None = None,
    ) -> dict[str, Any]:
        """Approve a queued task only from its exact bound owner and session."""
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 160:
            raise ValueError("task_id must be non-empty bounded text")
        owner_hash, session_hash = self._approval_identity(owner_id, session_id)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM agent_tasks WHERE id=? AND owner_hash=? AND session_hash=?
                   AND (? IS NULL OR task_type=?)""",
                (task_id, owner_hash, session_hash, task_type, task_type),
            ).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if row["status"] != "queued" or not row["approval_required"] or row["approved"]:
                raise ValueError("task is not awaiting owner approval")
            updated = db.execute(
                """UPDATE agent_tasks SET approved=1,updated_at=?
                   WHERE id=? AND owner_hash=? AND session_hash=?
                     AND status='queued' AND approval_required=1 AND approved=0
                     AND (? IS NULL OR task_type=?)""",
                (_stamp(), task_id, owner_hash, session_hash, task_type, task_type),
            )
            if updated.rowcount != 1:
                raise ValueError("task approval state changed concurrently")
            self._event(db, task_id, "owner_approved", {
                "approval_scope": "authenticated_owner_session",
            })
            return self._decode(
                db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            )

    def _task_plan_recovery_state(self, db, task_row) -> tuple[bool, bool]:
        """Return (pending_dispatch, invalid_checkpoint) from the durable plan state.

        This shared classifier is used by lease reclamation, deadline handling,
        and worker finalization so those lifecycle paths enforce one recovery
        boundary. A missing checkpoint means plan initialization has not begun.
        """
        try:
            payload = json.loads(task_row["payload_json"])
            if not isinstance(payload, dict) or "task_plan" not in payload:
                return False, False
            checkpoint_row = db.execute(
                "SELECT checkpoint_json,digest FROM agent_task_checkpoints WHERE task_id=?",
                (task_row["id"],),
            ).fetchone()
            if checkpoint_row is None:
                return False, False
            encoded = checkpoint_row["checkpoint_json"]
            actual_digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(actual_digest, checkpoint_row["digest"]):
                raise ValueError("checkpoint digest mismatch")
            checkpoint = json.loads(encoded)
            self._validate_checkpoint(checkpoint)
            from core.task_plan import validate_task_plan
            plan = validate_task_plan(payload["task_plan"])
            expected_plan_digest = hashlib.sha256(
                json.dumps(plan, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest()
            state = checkpoint["working_state"]
            schema_version = state.get("task_plan_schema_version")
            if schema_version is None:
                if (state.get("task_plan_completed_step_ids")
                        or state.get("task_plan_step_results")
                        or checkpoint["pending_step_id"] is not None
                        or "task_plan_dispatch_nonce_sha256" in state):
                    raise ValueError("checkpoint plan schema identity is missing")
            elif type(schema_version) is not int or schema_version != 1:
                raise ValueError("checkpoint plan schema identity is unsupported")
            if state.get("task_plan_digest") != expected_plan_digest:
                raise ValueError("checkpoint plan identity mismatch")
            pending = (
                checkpoint["pending_step_id"] is not None
                or "task_plan_dispatch_nonce_sha256" in state
            )
            return pending, False
        except (TypeError, ValueError, json.JSONDecodeError, KeyError,
                UnicodeError, RecursionError):
            return False, True

    def claim_next(
        self, worker_id: str, *, lease_seconds: int = 60,
        owner_id: str | None = None, session_id: str | None = None,
    ) -> dict[str, Any] | None:
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id must be non-empty text of at most 200 characters")
        if (owner_id is None) != (session_id is None):
            raise ValueError("owner_id and session_id must be provided together")
        owner_hash, session_hash = (
            self._approval_identity(owner_id, session_id)
            if owner_id is not None else (None, None)
        )
        lease_seconds = _positive_int(lease_seconds, "lease_seconds", maximum=3600)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _now()
            now_text = _stamp(now)
            lease = _stamp(now + timedelta(seconds=lease_seconds))
            # Reclaim expired leases. A task is requeued only if its retry budget remains.
            expired = db.execute(
                "SELECT * FROM agent_tasks WHERE status='running' AND ("
                "lease_expires_at IS NULL OR trim(lease_expires_at)='' "
                "OR julianday(lease_expires_at) IS NULL "
                "OR (lease_expires_at NOT LIKE '%+__:__' "
                "AND lease_expires_at NOT LIKE '%-__:__' "
                "AND upper(substr(lease_expires_at, -1)) != 'Z') "
                "OR julianday(lease_expires_at) <= julianday(?)"
                ") ORDER BY updated_at,id LIMIT 1000",
                (now_text,),
            ).fetchall()
            for row in expired:
                self._verify_event_chain(db, row["id"])
                lease_invalid = _parse_aware_timestamp(row["lease_expires_at"]) is None
                if not _lease_expired(row["lease_expires_at"], now):
                    continue
                approval = db.execute("SELECT status,claimed_at,completed_at FROM agent_task_tool_approvals WHERE task_id=?", (row["id"],)).fetchone()
                claimed_action = approval is not None and approval["status"] == "approved" and approval["claimed_at"] is not None
                unresolved_action = claimed_action and approval["completed_at"] is None
                completed_action = claimed_action and approval["completed_at"] is not None

                # A persisted pending task-plan step is an ambiguous dispatch.
                # Never let ordinary lease reclamation put it back on the queue:
                # the raw dispatch nonce is intentionally process-local, so only
                # the authenticated recovery workflow may reconcile this step.
                pending_plan_step, invalid_plan_checkpoint = self._task_plan_recovery_state(db, row)

                requires_plan_recovery = pending_plan_step or invalid_plan_checkpoint
                status = "failed" if (
                    (lease_invalid and not row["cancel_requested"])
                    or unresolved_action
                    or claimed_action
                    or requires_plan_recovery
                ) else (
                    "cancelled" if row["cancel_requested"] else (
                        "queued" if row["attempts"] < row["max_attempts"] else "failed"
                    )
                )
                if row["deadline_at"] and row["deadline_at"] <= now_text and status != "cancelled":
                    status = "failed"
                db.execute("""
                    UPDATE agent_tasks SET status=?,worker_id=NULL,lease_expires_at=NULL,
                        updated_at=?,error=? WHERE id=?
                """, (status, now_text,
                      "worker lease is invalid; execution quarantined" if lease_invalid and status != "cancelled" else
                      "approved tool action outcome requires recovery" if unresolved_action else
                      "cancelled by request" if status == "cancelled" else
                      "approved tool action completed; task continuation requires recovery" if completed_action else
                      "task-plan checkpoint integrity requires recovery review" if invalid_plan_checkpoint else
                      "pending task-plan step requires recovery" if pending_plan_step else
                      "worker lease expired",
                      row["id"]))
                event_name = ("cancellation_finalized_after_lease_expiry" if status == "cancelled" else
                              "worker_lease_invalid" if lease_invalid else
                              "tool_action_claimed_worker_lease_expired" if unresolved_action else
                              "tool_action_completed_worker_lease_expired" if completed_action else
                              "task_plan_checkpoint_invalid_worker_lease_expired" if invalid_plan_checkpoint else
                              "task_plan_step_worker_lease_expired" if pending_plan_step else
                              "lease_expired")
                self._event(db, row["id"], event_name, {"next_status": status})
            # Expired queued jobs are failed before claiming.
            overdue = db.execute(
                "SELECT id FROM agent_tasks WHERE status='queued' AND deadline_at IS NOT NULL AND deadline_at <= ?",
                (now_text,),
            ).fetchall()
            for row in overdue:
                self._verify_event_chain(db, row["id"])
                db.execute(
                    "UPDATE agent_tasks SET status='failed',awaiting_tool_approval=0,updated_at=?,error=? WHERE id=?",
                    (now_text, "task deadline expired before execution", row["id"]),
                )
                db.execute("UPDATE agent_task_tool_approvals SET status='expired',updated_at=? WHERE task_id=? AND status='pending'", (now_text, row["id"]))
                self._event(db, row["id"], "deadline_expired")
            row = db.execute("""
                SELECT * FROM agent_tasks
                WHERE status='queued' AND approved=1 AND awaiting_tool_approval=0
                  AND (deadline_at IS NULL OR deadline_at > ?)
                  AND attempts < max_attempts
                  AND (? IS NULL OR owner_hash=?)
                  AND (? IS NULL OR session_hash=?)
                ORDER BY created_at, id LIMIT 1
            """, (now_text, owner_hash, owner_hash, session_hash, session_hash)).fetchone()
            if row is None:
                return None
            self._verify_event_chain(db, row["id"])
            db.execute("""
                UPDATE agent_tasks SET status='running',attempts=attempts+1,worker_id=?,
                    lease_expires_at=?,updated_at=?,error=NULL WHERE id=?
            """, (worker_id.strip(), lease, now_text, row["id"]))
            self._event(db, row["id"], "claimed", {"worker_id": worker_id.strip(), "attempt": row["attempts"] + 1})
            return self._decode(
                db.execute("SELECT * FROM agent_tasks WHERE id=?", (row["id"],)).fetchone(),
                include_memory_scope=True,
            )

    def heartbeat(self, task_id: str, worker_id: str, *, lease_seconds: int = 60) -> dict[str, Any]:
        lease_seconds = _positive_int(lease_seconds, "lease_seconds", maximum=3600)
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now_dt = _now()
            now = _stamp(now_dt)
            lease = _stamp(now_dt + timedelta(seconds=lease_seconds))
            row = db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if row["status"] != "running" or row["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(row["lease_expires_at"], now):
                raise ValueError("worker lease has expired")
            if row["deadline_at"] and row["deadline_at"] <= now:
                approval = db.execute(
                    "SELECT status,claimed_at,completed_at FROM agent_task_tool_approvals WHERE task_id=?",
                    (task_id,),
                ).fetchone()
                claimed_action = (
                    approval is not None and approval["status"] == "approved"
                    and approval["claimed_at"] is not None
                )
                unresolved_action = claimed_action and approval["completed_at"] is None
                completed_action = claimed_action and approval["completed_at"] is not None

                pending_plan_step, invalid_plan_checkpoint = self._task_plan_recovery_state(db, row)

                requires_recovery = (
                    unresolved_action or claimed_action
                    or pending_plan_step or invalid_plan_checkpoint
                )
                if requires_recovery:
                    next_status = "failed"
                    if unresolved_action:
                        error = "approved tool action outcome requires recovery"
                        event_name = "approved_tool_action_deadline_expired_recovery_required"
                    elif invalid_plan_checkpoint:
                        error = "task plan checkpoint integrity requires recovery"
                        event_name = "task_plan_checkpoint_invalid_worker_deadline_expired"
                    else:
                        error = "task plan step outcome requires recovery"
                        event_name = "task_plan_step_worker_deadline_expired"
                elif row["cancel_requested"]:
                    next_status = "cancelled"
                    error = "cancelled by request"
                    event_name = "cancellation_finalized"
                else:
                    next_status = "failed"
                    error = (
                        "approved tool action completed; task continuation requires recovery"
                        if completed_action else "task deadline expired"
                    )
                    event_name = "deadline_expired"
                db.execute(
                    "UPDATE agent_tasks SET status=?,updated_at=?,error=?,worker_id=NULL,"
                    "lease_expires_at=NULL,result_json=NULL WHERE id=?",
                    (next_status, now, error, task_id),
                )
                self._event(db, task_id, event_name)
                return self._decode(db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone())
            db.execute("UPDATE agent_tasks SET lease_expires_at=?,updated_at=? WHERE id=?", (lease, now, task_id))
            self._event(db, task_id, "heartbeat", {"worker_id": worker_id.strip()})
            return self._decode(db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone())

    def complete(self, task_id: str, worker_id: str, result: Any) -> dict[str, Any]:
        try:
            result_json = json.dumps(
                result, ensure_ascii=False, allow_nan=False, sort_keys=True,
                separators=(",", ":"),
            )
            result_bytes = result_json.encode("utf-8", errors="strict")
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise ValueError("result must be finite, strict UTF-8 JSON data") from exc
        if len(result_bytes) > MAX_TASK_RESULT_BYTES:
            raise ValueError("task result exceeds the durable storage limit")
        return self._finish(task_id, worker_id, "succeeded", result_json=result_json)

    def fail(self, task_id: str, worker_id: str, error: str, *, retryable: bool = True) -> dict[str, Any]:
        if not isinstance(error, str) or not error.strip():
            raise ValueError("error must be non-empty text")
        if not isinstance(retryable, bool):
            raise TypeError("retryable must be a boolean")
        return self._finish(task_id, worker_id, "failed", error=error.strip()[:1000], retryable=retryable)

    def _finish(self, task_id, worker_id, status, *, result_json=None, error=None, retryable=False):
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            row = db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("task not found")
            if row["status"] != "running" or row["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(row["lease_expires_at"], now):
                raise ValueError("worker lease has expired")
            if status == "succeeded":
                task_payload = json.loads(row["payload_json"])
                if isinstance(task_payload, dict) and "task_plan" in task_payload:
                    from core.task_plan import validate_task_plan

                    plan = validate_task_plan(task_payload["task_plan"])
                    plan_step_ids = [step["id"] for step in plan["steps"]]
                    plan_digest = hashlib.sha256(
                        json.dumps(plan, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":"), allow_nan=False).encode("utf-8")
                    ).hexdigest()
                    checkpoint_row = db.execute(
                        "SELECT version,checkpoint_json,digest FROM agent_task_checkpoints WHERE task_id=?",
                        (task_id,),
                    ).fetchone()
                    if checkpoint_row is None:
                        raise ValueError("task plan cannot succeed without a durable checkpoint")
                    checkpoint_json = checkpoint_row["checkpoint_json"]
                    actual_checkpoint_digest = hashlib.sha256(checkpoint_json.encode("utf-8")).hexdigest()
                    if not hmac.compare_digest(actual_checkpoint_digest, checkpoint_row["digest"]):
                        raise ValueError("task plan checkpoint integrity check failed at completion")
                    checkpoint = json.loads(checkpoint_json)
                    self._validate_checkpoint(checkpoint)
                    state = checkpoint["working_state"]
                    checkpoint_completed = state.get("task_plan_completed_step_ids")
                    checkpoint_results = state.get("task_plan_step_results")
                    if (checkpoint["pending_step_id"] is not None
                            or "task_plan_dispatch_nonce_sha256" in state
                            or state.get("task_plan_digest") != plan_digest
                            or type(state.get("task_plan_schema_version")) is not int
                            or state.get("task_plan_schema_version") != 1
                            or not isinstance(checkpoint_completed, list)
                            or len(checkpoint_completed) != len(plan_step_ids)
                            or set(checkpoint_completed) != set(plan_step_ids)
                            or not isinstance(checkpoint_results, dict)
                            or set(checkpoint_results) != set(plan_step_ids)):
                        raise ValueError("task plan checkpoint is incomplete at terminal completion")
                    # Verify the exact persisted completion order is a valid
                    # dependency-ready sequence, not merely a matching set.
                    from core.task_plan import ready_task_steps
                    validated_prefix = []
                    for completed_step_id in checkpoint_completed:
                        ready = ready_task_steps(plan, validated_prefix)
                        if not ready or ready[0]["id"] != completed_step_id:
                            raise ValueError("task plan checkpoint completion order is dependency-inconsistent")
                        validated_prefix.append(completed_step_id)
                    completion = json.loads(result_json)
                    if not isinstance(completion, dict) or completion.get("status") != "completed":
                        raise ValueError("task plan terminal result does not declare successful completion")
                    completed_ids = completion.get("task_plan_completed_step_ids")
                    if completed_ids != checkpoint_completed:
                        raise ValueError("task plan terminal result does not match completed checkpoint order")
                    records = completion.get("task_plan_step_results")
                    omitted_ids = completion.get("task_plan_step_result_records_omitted")
                    if not isinstance(records, dict) or not isinstance(omitted_ids, list):
                        raise ValueError("task plan terminal result records are malformed")
                    if (any(not isinstance(item, str) for item in omitted_ids)
                            or len(set(omitted_ids)) != len(omitted_ids)
                            or set(records).intersection(omitted_ids)
                            or set(records).union(omitted_ids) != set(plan_step_ids)):
                        raise ValueError("task plan terminal result projection is incomplete")
                    stored_records = checkpoint_results
                    from core.task_plan_results import validate_step_result_record
                    event_integrity = self._verify_event_chain(db, task_id)
                    recovery_audit_rows = db.execute(
                        "SELECT event,details_json FROM agent_task_events WHERE task_id=? "
                        "AND event='task_plan_step_recovery_completed' ORDER BY sequence",
                        (task_id,),
                    ).fetchall()
                    recovery_audits = []
                    for audit_row in recovery_audit_rows:
                        try:
                            audit_details = json.loads(audit_row["details_json"])
                        except (TypeError, ValueError, json.JSONDecodeError) as exc:
                            raise ValueError("task-plan recovery audit event is malformed") from exc
                        if not isinstance(audit_details, dict):
                            raise ValueError("task-plan recovery audit event is malformed")
                        recovery_audits.append(audit_details)
                    audit_step_ids = [
                        audit.get("step_id") for audit in recovery_audits
                    ]
                    if (any(not isinstance(step_id, str) or not step_id.strip()
                            for step_id in audit_step_ids)
                            or len(set(audit_step_ids)) != len(audit_step_ids)):
                        raise ValueError("task-plan recovery audit history has duplicate or invalid step identities")
                    recovered_step_ids = {
                        step_id for step_id, record in stored_records.items()
                        if isinstance(record, dict)
                        and isinstance(record.get("provenance"), dict)
                        and record["provenance"].get("origin") == "operator_recovery"
                    }
                    if set(audit_step_ids) != recovered_step_ids:
                        raise ValueError("task-plan recovery audit history does not exactly cover recovered results")
                    if recovered_step_ids and event_integrity["integrity_status"] != "verified":
                        raise ValueError("task-plan recovery evidence is legacy-unverified")
                    projected_bytes = 0
                    for step_id in plan_step_ids:
                        stored_record = validate_step_result_record(
                            stored_records[step_id], task_id=task_id,
                            step_id=step_id, plan_digest=plan_digest,
                        )
                        provenance = stored_record["provenance"]
                        if provenance.get("origin") == "operator_recovery":
                            expected_audit = {
                                "step_id": step_id,
                                "plan_digest": plan_digest,
                                "result_sha256": hashlib.sha256(
                                    json.dumps(stored_record, ensure_ascii=False, sort_keys=True,
                                               separators=(",", ":"), allow_nan=False).encode("utf-8")
                                ).hexdigest(),
                                "recovery_resolution": "confirmed_completed",
                                "actor_id": provenance["actor_id"],
                                "resolution_reference": provenance["resolution_reference"],
                            }
                            matching_audits = [
                                audit for audit in recovery_audits
                                if audit.get("step_id") == step_id
                            ]
                            if (len(matching_audits) != 1
                                    or any(matching_audits[0].get(key) != value
                                           for key, value in expected_audit.items())):
                                raise ValueError(
                                    "task-plan recovered result does not match its durable recovery audit event"
                                )
                        if step_id in records:
                            terminal_record = validate_step_result_record(
                                records[step_id], task_id=task_id,
                                step_id=step_id, plan_digest=plan_digest,
                            )
                            stored_json = json.dumps(
                                stored_record, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), allow_nan=False,
                            )
                            terminal_json = json.dumps(
                                terminal_record, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), allow_nan=False,
                            )
                            if not hmac.compare_digest(stored_json, terminal_json):
                                raise ValueError("task plan terminal result differs from durable checkpoint")
                            projected_bytes += len(terminal_json.encode("utf-8"))
                    if projected_bytes > 4_000:
                        raise ValueError("task plan terminal result projection exceeds its storage budget")
            pending_plan_step, invalid_plan_checkpoint = self._task_plan_recovery_state(db, row)

            approval = db.execute(
                "SELECT status,claimed_at,completed_at FROM agent_task_tool_approvals WHERE task_id=?", (task_id,)
            ).fetchone()
            claimed_action = approval is not None and approval["status"] == "approved" and approval["claimed_at"] is not None
            unresolved_action = claimed_action and approval["completed_at"] is None
            completed_action = claimed_action and approval["completed_at"] is not None
            recovery_event = None
            if unresolved_action:
                status, error, result_json = "failed", "approved tool action outcome requires recovery", None
                recovery_event = "approved_tool_action_finalization_recovery_required"
                retryable = False
            elif invalid_plan_checkpoint:
                status, error, result_json = "failed", "task plan checkpoint integrity requires recovery", None
                recovery_event = "task_plan_checkpoint_invalid_worker_finalization"
                retryable = False
            elif pending_plan_step:
                status, error, result_json = "failed", "task plan step outcome requires recovery", None
                recovery_event = "task_plan_step_worker_finalization_recovery_required"
                retryable = False
            elif row["cancel_requested"]:
                status, error, result_json = "cancelled", "cancelled by request", None
                retryable = False
            elif row["deadline_at"] and row["deadline_at"] <= now:
                status, error, result_json = "failed", "task deadline expired", None
                retryable = False
            if completed_action and status == "failed":
                retryable = False
                error = error or "approved tool action completed; task continuation requires recovery"
            next_status = "queued" if status == "failed" and retryable and row["attempts"] < row["max_attempts"] and not (
                row["deadline_at"] and row["deadline_at"] <= now
            ) else status
            db.execute("""
                UPDATE agent_tasks SET status=?,updated_at=?,worker_id=NULL,lease_expires_at=NULL,
                    result_json=?,error=? WHERE id=?
            """, (next_status, now, result_json if next_status == "succeeded" else None,
                  error if next_status == "failed" else None, task_id))
            event_name = recovery_event or (
                "cancellation_acknowledged" if next_status == "cancelled" else (
                    "retry_scheduled" if next_status == "queued" else next_status
                )
            )
            event_details = {"retryable": retryable} if status == "failed" else {}
            if next_status == "succeeded":
                # Bind the terminal journal event to the exact canonical result
                # committed in the same SQLite transaction.
                event_details["result_sha256"] = hashlib.sha256(
                    result_json.encode("utf-8")
                ).hexdigest()
            self._event(db, task_id, event_name, event_details)
            return self._decode(db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone())

    def finish_cancelled(self, task_id: str, worker_id: str) -> dict[str, Any]:
        """Acknowledge cooperative cancellation while preserving worker fencing."""
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        with self._session() as db:
            row = db.execute(
                "SELECT status, worker_id, cancel_requested FROM agent_tasks WHERE id=?",
                (task_id,),
            ).fetchone()
        if row is None:
            raise KeyError("task not found")
        if row["status"] != "running" or row["worker_id"] != worker_id.strip():
            raise ValueError("task is not owned by this running worker")
        if not row["cancel_requested"]:
            raise ValueError("task cancellation has not been requested")
        return self._finish(task_id, worker_id, "cancelled", error="cancelled by request")

    def cancel_for_owner(
        self, task_id: str, *, owner_id: str, session_id: str,
        task_type: str | None = None,
    ) -> dict[str, Any]:
        """Request cancellation only for a task in the exact owner/session scope."""
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 160:
            raise ValueError("task_id must be non-empty bounded text")
        owner_hash, session_hash = self._approval_identity(owner_id, session_id)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            row = db.execute(
                """SELECT * FROM agent_tasks
                   WHERE id=? AND owner_hash=? AND session_hash=?
                     AND (? IS NULL OR task_type=?)""",
                (task_id, owner_hash, session_hash, task_type, task_type),
            ).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if row["status"] in TERMINAL:
                return self._decode(row)
            if row["status"] == "running":
                if not row["cancel_requested"]:
                    db.execute(
                        """UPDATE agent_tasks SET cancel_requested=1,updated_at=?,error=?
                           WHERE id=? AND owner_hash=? AND session_hash=?
                             AND status='running' AND cancel_requested=0
                             AND (? IS NULL OR task_type=?)""",
                        (now, "cancellation requested", task_id, owner_hash, session_hash, task_type, task_type),
                    )
                    self._event(db, task_id, "cancellation_requested", {
                        "requested_by_owner_hash": owner_hash,
                    })
            else:
                updated = db.execute(
                    """UPDATE agent_tasks SET status='cancelled',awaiting_tool_approval=0,
                       updated_at=?,worker_id=NULL,lease_expires_at=NULL,error=?
                       WHERE id=? AND owner_hash=? AND session_hash=? AND status='queued'
                         AND (? IS NULL OR task_type=?)""",
                    (now, "cancelled by request", task_id, owner_hash, session_hash, task_type, task_type),
                )
                if updated.rowcount != 1:
                    raise ValueError("task state changed concurrently")
                db.execute(
                    """UPDATE agent_task_tool_approvals SET status='expired',updated_at=?
                       WHERE task_id=? AND (
                           status='pending' OR
                           (status='approved' AND claimed_at IS NULL)
                       )""",
                    (now, task_id),
                )
                self._event(db, task_id, "cancelled", {"requested_by": "authenticated_owner"})
            return self._decode(
                db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            )

    def cancel(self, task_id: str, *, requested_by: str) -> dict[str, Any]:
        if not isinstance(requested_by, str) or not requested_by.strip():
            raise ValueError("requested_by must be non-empty text")
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            row = db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if row["status"] in TERMINAL:
                return self._decode(row)
            if row["status"] == "running":
                # Preserve worker ownership and lease until it observes the signal
                # and acknowledges cancellation. Never make an active task claimable.
                if not row["cancel_requested"]:
                    db.execute(
                        "UPDATE agent_tasks SET cancel_requested=1,updated_at=?,error=? WHERE id=?",
                        (now, "cancellation requested", task_id),
                    )
                    self._event(db, task_id, "cancellation_requested",
                                {"requested_by": requested_by.strip()[:200]})
            else:
                db.execute(
                    "UPDATE agent_tasks SET status='cancelled',awaiting_tool_approval=0,updated_at=?,worker_id=NULL,"
                    "lease_expires_at=NULL,error=? WHERE id=?",
                    (now, "cancelled by request", task_id),
                )
                db.execute(
                    """UPDATE agent_task_tool_approvals SET status='expired',updated_at=?
                       WHERE task_id=? AND (
                           status='pending' OR
                           (status='approved' AND claimed_at IS NULL)
                       )""",
                    (now, task_id),
                )
                self._event(db, task_id, "cancelled",
                            {"requested_by": requested_by.strip()[:200]})
            return self._decode(db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone())

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._session() as db:
            return self._decode(db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone())

    def get_for_owner(
        self, task_id: str, *, owner_id: str, session_id: str,
        max_result_bytes: int = 16_384, task_type: str | None = None,
        include_payload: bool = True,
    ) -> dict[str, Any] | None:
        """Fetch a task in its exact owner/session/type scope with a bounded result read.

        Missing, unbound, or mismatched identities all return None so callers
        cannot distinguish another owner's task ID from a nonexistent one.
        Oversized result JSON is measured in SQLite and is not materialized.
        """
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 160:
            raise ValueError("task_id must be non-empty bounded text")
        if type(max_result_bytes) is not int or not 256 <= max_result_bytes <= 16_384:
            raise ValueError("max_result_bytes must be between 256 and 16384")
        if type(include_payload) is not bool:
            raise TypeError("include_payload must be a boolean")
        owner_hash, session_hash = self._approval_identity(owner_id, session_id)
        with self._session() as db:
            db.execute("BEGIN")
            row = db.execute(
                """
                SELECT id,idempotency_key,task_type,
                       CASE WHEN ?=1 AND length(CAST(payload_json AS BLOB)) <= 65536
                            THEN payload_json ELSE NULL END AS payload_json,
                       status,created_at,updated_at,deadline_at,max_attempts,attempts,
                       budget_tokens,budget_seconds,approval_required,approved,
                       cancel_requested,awaiting_tool_approval,owner_hash,session_hash,
                       worker_id,lease_expires_at,
                       CASE WHEN result_json IS NULL OR length(CAST(result_json AS BLOB)) <= ?
                            THEN result_json ELSE NULL END AS result_json,
                       error,
                       COALESCE(length(CAST(result_json AS BLOB)), 0) AS result_bytes,
                       COALESCE(length(CAST(payload_json AS BLOB)), 0) AS payload_bytes
                FROM agent_tasks
                WHERE id=? AND owner_hash=? AND session_hash=?
                  AND (? IS NULL OR task_type=?)
                """,
                (int(include_payload), max_result_bytes, task_id, owner_hash, session_hash, task_type, task_type),
            ).fetchone()
            if row is not None:
                self._verify_event_chain(db, task_id)
                row = dict(row)
                record = dict(row)
                # Only bounded JSON aliases are selected; the unbounded source
                # columns are never included in the SQLite result row.
                payload_json = record.pop("payload_json")
                result_json = record.pop("result_json")
                record["result"] = json.loads(result_json) if result_json is not None else None
                record["payload"] = json.loads(payload_json) if payload_json is not None else None
                record["approval_required"] = bool(record["approval_required"])
                record["approved"] = bool(record["approved"])
                record["cancel_requested"] = bool(record.get("cancel_requested", 0))
                record["awaiting_tool_approval"] = bool(record.get("awaiting_tool_approval", 0))
                record.pop("owner_hash", None)
                record.pop("session_hash", None)
            else:
                record = None
            if record is None:
                return None
            # The SQL predicate above is the authority for these identity
            # values. Return the requested canonical scope only after the
            # database has matched both one-way hashes; raw identities are
            # never persisted in the task row.
            record["task_id"] = record["id"]
            record["owner_id"] = owner_id
            record["session_id"] = session_id
            return record

    def get_completion_event_for_owner(
        self, task_id: str, *, owner_id: str, session_id: str,
        task_type: str | None = None,
    ) -> dict[str, Any] | None:
        """Return the latest task event only inside the exact owner/session scope."""
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 160:
            raise ValueError("task_id must be non-empty bounded text")
        if task_type is not None and (
            not isinstance(task_type, str) or not task_type.strip() or len(task_type) > 120
        ):
            raise ValueError("task_type must be bounded non-empty text")
        owner_hash, session_hash = self._approval_identity(owner_id, session_id)
        with self._session() as db:
            db.execute("BEGIN")
            owned = db.execute(
                "SELECT 1 FROM agent_tasks WHERE id=? AND owner_hash=? AND session_hash=? "
                "AND (? IS NULL OR task_type=?)",
                (task_id, owner_hash, session_hash, task_type, task_type),
            ).fetchone()
            if owned is None:
                return None
            self._verify_event_chain(db, task_id)
            row = db.execute(
                """SELECT e.sequence,e.task_id,e.at,e.event,
                          CASE WHEN length(CAST(e.details_json AS BLOB)) <= 4096
                               THEN e.details_json ELSE NULL END AS bounded_details_json
                   FROM agent_task_events e
                   JOIN agent_tasks t ON t.id=e.task_id
                   WHERE e.task_id=? AND t.owner_hash=? AND t.session_hash=?
                     AND (? IS NULL OR t.task_type=?)
                   ORDER BY e.sequence DESC LIMIT 1""",
                (task_id, owner_hash, session_hash, task_type, task_type),
            ).fetchone()
        if row is None:
            return None
        return {
            "sequence": row["sequence"], "task_id": row["task_id"],
            "at": row["at"], "event": row["event"],
            "details": self._project_owner_event_details(row["bounded_details_json"]),
        }

    def list_tasks_for_owner(
        self, *, owner_id: str, session_id: str, status: str | None = None,
        limit: int = 50, max_result_bytes: int = 16_384,
        task_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """List only tasks bound to the exact authenticated owner/session."""
        limit = _positive_int(limit, "limit", maximum=100)
        if status is not None and status not in STATUSES:
            raise ValueError("invalid task status")
        if type(max_result_bytes) is not int or not 256 <= max_result_bytes <= 16_384:
            raise ValueError("max_result_bytes must be between 256 and 16384")
        if task_type is not None and (not isinstance(task_type, str) or not task_type.strip() or len(task_type) > 120):
            raise ValueError("task_type must be bounded non-empty text")
        owner_hash, session_hash = self._approval_identity(owner_id, session_id)
        with self._session() as db:
            rows = db.execute(
                """
                SELECT id FROM agent_tasks
                WHERE owner_hash=? AND session_hash=?
                  AND (? IS NULL OR status=?)
                  AND (? IS NULL OR task_type=?)
                ORDER BY created_at DESC,id DESC LIMIT ?
                """,
                (owner_hash, session_hash, status, status, task_type, task_type, limit),
            ).fetchall()
        return [
            item for row in rows
            if (item := self.get_for_owner(
                row["id"], owner_id=owner_id, session_id=session_id,
                max_result_bytes=max_result_bytes, task_type=task_type,
                include_payload=False,
            )) is not None
        ]

    def events_for_owner(
        self, task_id: str, *, owner_id: str, session_id: str,
        after_sequence: int = 0, limit: int = 100, task_type: str | None = None,
    ) -> list[dict[str, Any]] | None:
        """Read bounded task events only when the exact owner/session owns task."""
        if (not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 160
                or type(after_sequence) is not int or after_sequence < 0
                or type(limit) is not int or not 1 <= limit <= 200):
            raise ValueError("invalid task event query")
        if task_type is not None and (not isinstance(task_type, str) or not task_type.strip() or len(task_type) > 120):
            raise ValueError("task_type must be bounded non-empty text")
        owner_hash, session_hash = self._approval_identity(owner_id, session_id)
        with self._session() as db:
            # Keep authorization and page retrieval on one SQLite read snapshot.
            db.execute("BEGIN")
            owned = db.execute(
                """SELECT 1 FROM agent_tasks WHERE id=? AND owner_hash=? AND session_hash=?
                   AND (? IS NULL OR task_type=?)""",
                (task_id, owner_hash, session_hash, task_type, task_type),
            ).fetchone()
            if owned is None:
                return None
            self._verify_event_chain(db, task_id)
            rows = db.execute(
                """SELECT sequence,task_id,at,event,
                          CASE WHEN length(CAST(details_json AS BLOB)) <= 4096
                               THEN details_json ELSE NULL END AS bounded_details_json
                   FROM agent_task_events
                   WHERE task_id=? AND sequence>?
                   ORDER BY sequence LIMIT ?""",
                (task_id, after_sequence, limit),
            ).fetchall()
        return [
            {
                "sequence": row["sequence"], "task_id": row["task_id"],
                "at": row["at"], "event": row["event"],
                "details": self._project_owner_event_details(row["bounded_details_json"]),
            }
            for row in rows
        ]

    @staticmethod
    def _project_owner_event_details(raw: str | None) -> dict[str, Any]:
        """Project internal event JSON onto a bounded, owner-safe audit schema."""
        if not isinstance(raw, str):
            return {"details_omitted": True}
        try:
            details = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            return {"details_omitted": True}
        if not isinstance(details, dict):
            return {"details_omitted": True}
        projected: dict[str, Any] = {}
        string_limits = {
            "actor_id": 128,
            "resolution_reference": 160,
            "step_id": 120,
            "plan_digest": 64,
            "result_sha256": 64,
            "checkpoint_digest": 64,
            "recovery_resolution": 32,
            "integrity_status": 32,
            "next_task_status": 16,
            "status": 16,
        }
        integer_fields = {"version", "checkpoint_version", "previous_version", "attempt", "max_attempts"}
        approval_scope = details.get("approval_scope")
        if approval_scope == "authenticated_owner_session":
            projected["approval_scope"] = approval_scope
        for key, maximum in string_limits.items():
            value = details.get(key)
            if (isinstance(value, str) and value and len(value) <= maximum
                    and not any(ord(char) < 32 for char in value)):
                if key in {"plan_digest", "result_sha256", "checkpoint_digest"} and not re.fullmatch(r"[0-9a-f]{64}", value):
                    continue
                if key == "recovery_resolution" and value not in {"confirmed_completed", "confirmed_not_executed"}:
                    continue
                if key in {"status", "next_task_status"} and value not in STATUSES:
                    continue
                projected[key] = value
        for key in integer_fields:
            value = details.get(key)
            if type(value) is int and 0 <= value <= 1_000_000:
                projected[key] = value
        if type(details.get("lease_expired")) is bool:
            projected["lease_expired"] = details["lease_expired"]
        return projected

    def list_tasks(self, *, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        limit = _positive_int(limit, "limit", maximum=1000)
        if status is not None and status not in STATUSES:
            raise ValueError("invalid task status")
        with self._session() as db:
            db.execute("BEGIN")
            if status:
                rows = db.execute(
                    "SELECT * FROM agent_tasks WHERE status=? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM agent_tasks ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            task_ids = [row["id"] for row in rows]
            for task_id in task_ids:
                self._verify_event_chain(db, task_id)
            return [self._decode(row) for row in rows]



    @staticmethod
    def _approval_identity(owner_id: str, session_id: str) -> tuple[str, str]:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError('owner_id must be non-empty text of at most 256 characters')
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 256:
            raise ValueError('session_id must be non-empty text of at most 256 characters')
        return (hashlib.sha256(owner_id.strip().encode()).hexdigest(),
                hashlib.sha256(session_id.strip().encode()).hexdigest())

    def request_tool_approval(self, task_id: str, worker_id: str, action: dict[str, Any], *,
                              owner_id: str | None = None, session_id: str | None = None,
                              expires_in_seconds: int = 900) -> dict[str, Any]:
        '''Persist one exact action for owner review; never dispatches a tool.

        Workers may omit raw owner/session identifiers: in that case the approval
        is bound to the opaque hashes already stored on the authenticated task.
        '''
        expires_in_seconds = _positive_int(expires_in_seconds, 'expires_in_seconds', maximum=86400)
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError('worker_id must be non-empty text of at most 200 characters')
        if (owner_id is None) != (session_id is None):
            raise ValueError('owner_id and session_id must be supplied together')
        identity = self._approval_identity(owner_id, session_id) if owner_id is not None else None
        required = {'kind', 'tool_name', 'call_id', 'arguments'}
        if not isinstance(action, dict) or set(action) != required:
            raise ValueError('action must be an exact structured tool-call snapshot')
        if (action.get('kind') != 'structured_tool_call'
                or not isinstance(action.get('tool_name'), str)
                or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,127}', action['tool_name'])
                or not isinstance(action.get('call_id'), str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', action['call_id'])
                or not isinstance(action.get('arguments'), dict)):
            raise ValueError('action snapshot is invalid')
        try:
            action_json = json.dumps(action, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
        except (TypeError, ValueError) as exc:
            raise ValueError('action must contain finite JSON-compatible values') from exc
        arguments_json = json.dumps(action['arguments'], ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        if len(arguments_json.encode('utf-8')) > 8000 or len(action_json.encode('utf-8')) > 12000:
            raise ValueError('action snapshot exceeds the size limit')
        digest = hashlib.sha256(action_json.encode('utf-8')).hexdigest()
        with self._session() as db:
            db.execute('BEGIN IMMEDIATE')
            now_dt = _now()
            now = _stamp(now_dt)
            expires = _stamp(now_dt + timedelta(seconds=expires_in_seconds))
            task = db.execute('SELECT * FROM agent_tasks WHERE id=?', (task_id,)).fetchone()
            if task is None:
                raise KeyError('task not found')
            self._verify_event_chain(db, task_id)
            if task['status'] != 'running' or task['worker_id'] != worker_id.strip():
                raise ValueError('task is not owned by this running worker')
            if _lease_expired(task['lease_expires_at'], now):
                raise ValueError('worker lease has expired')
            if task['deadline_at'] and task['deadline_at'] <= now:
                raise ValueError('task deadline has expired')
            if task['cancel_requested']:
                raise ValueError('task cancellation has been requested')
            if task['owner_hash'] is None or task['session_hash'] is None:
                raise ValueError('task has no authenticated owner/session binding')
            if identity is not None and (
                not hmac.compare_digest(task['owner_hash'], identity[0])
                or not hmac.compare_digest(task['session_hash'], identity[1])
            ):
                raise ValueError('task owner/session identity mismatch')
            owner_hash, session_hash = task['owner_hash'], task['session_hash']
            existing = db.execute('SELECT status FROM agent_task_tool_approvals WHERE task_id=?', (task_id,)).fetchone()
            if existing and existing['status'] in {'pending', 'approved'}:
                raise ValueError('task already has an unresolved tool approval')
            db.execute('''INSERT INTO agent_task_tool_approvals(task_id,status,action_json,action_digest,owner_hash,session_hash,expires_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET status=excluded.status,action_json=excluded.action_json,action_digest=excluded.action_digest,owner_hash=excluded.owner_hash,session_hash=excluded.session_hash,expires_at=excluded.expires_at,created_at=excluded.created_at,updated_at=excluded.updated_at''',
                       (task_id, 'pending', action_json, digest, owner_hash, session_hash, expires, now, now))
            db.execute("UPDATE agent_tasks SET status='queued',awaiting_tool_approval=1,worker_id=NULL,lease_expires_at=NULL,updated_at=?,error=NULL WHERE id=?", (now, task_id))
            self._event(db, task_id, 'tool_approval_requested', {'action_digest': digest, 'expires_at': expires})
            return {'task_id': task_id, 'status': 'pending', 'action': json.loads(action_json), 'action_digest': digest, 'expires_at': expires}

    def approve_tool_action(self, task_id: str, *, owner_id: str, session_id: str,
                            action_digest: str, approved_by: str) -> dict[str, Any]:
        '''Approve the exact stored action under its original owner and session.'''
        owner_hash, session_hash = self._approval_identity(owner_id, session_id)
        if not isinstance(action_digest, str) or len(action_digest) != 64:
            raise ValueError('action_digest must be a SHA-256 hex digest')
        try:
            int(action_digest, 16)
        except ValueError as exc:
            raise ValueError('action_digest must be a SHA-256 hex digest') from exc
        if not isinstance(approved_by, str) or not approved_by.strip() or len(approved_by) > 256:
            raise ValueError('approved_by must be non-empty text of at most 256 characters')
        if not hmac.compare_digest(approved_by.strip(), owner_id.strip()):
            raise ValueError('approved_by must match the authenticated owner identity')
        with self._session() as db:
            db.execute('BEGIN IMMEDIATE')
            now = _stamp()
            task = db.execute('SELECT * FROM agent_tasks WHERE id=?', (task_id,)).fetchone()
            if task is None:
                raise KeyError('task not found')
            self._verify_event_chain(db, task_id)
            pending = db.execute('SELECT * FROM agent_task_tool_approvals WHERE task_id=?', (task_id,)).fetchone()
            if pending is None or pending['status'] != 'pending':
                raise ValueError('no pending tool approval exists')
            if not hmac.compare_digest(pending['owner_hash'], owner_hash) or not hmac.compare_digest(pending['session_hash'], session_hash):
                raise ValueError('tool approval identity mismatch')
            if not hmac.compare_digest(pending['action_digest'], action_digest):
                raise ValueError('approved action digest does not match pending action')
            if pending['expires_at'] <= now:
                db.execute("UPDATE agent_task_tool_approvals SET status='expired',updated_at=? WHERE task_id=?", (now, task_id))
                db.execute("UPDATE agent_tasks SET awaiting_tool_approval=0,status='failed',updated_at=?,error=? WHERE id=?", (now, 'tool approval expired', task_id))
                self._event(db, task_id, 'tool_approval_expired')
                return {'task_id': task_id, 'status': 'expired', 'action_digest': pending['action_digest']}
            if task['status'] != 'queued' or not task['awaiting_tool_approval'] or task['cancel_requested']:
                raise ValueError('task is no longer waiting for tool approval')
            db.execute("UPDATE agent_task_tool_approvals SET status='approved',updated_at=? WHERE task_id=?", (now, task_id))
            db.execute('UPDATE agent_tasks SET awaiting_tool_approval=0,updated_at=? WHERE id=?', (now, task_id))
            self._event(db, task_id, 'tool_action_approved', {'action_digest': pending['action_digest'], 'approved_by': approved_by.strip()[:200]})
            return {'task_id': task_id, 'status': 'approved', 'action_digest': pending['action_digest']}

    def get_approved_tool_action(self, task_id: str, worker_id: str) -> dict[str, Any] | None:
        '''Atomically claim an approved action once for its active worker.

        A claimed action is never automatically replayed after worker loss. The
        execution ledger/recovery path must resolve ambiguous dispatch outcomes.
        '''
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError('worker_id must be non-empty text')
        with self._session() as db:
            db.execute('BEGIN IMMEDIATE')
            now = _stamp()
            task = db.execute('SELECT status,worker_id,cancel_requested,deadline_at,lease_expires_at FROM agent_tasks WHERE id=?', (task_id,)).fetchone()
            if task is None:
                raise KeyError('task not found')
            self._verify_event_chain(db, task_id)
            if task['status'] != 'running' or task['worker_id'] != worker_id.strip() or task['cancel_requested']:
                raise ValueError('task is not owned by this active worker')
            if _lease_expired(task['lease_expires_at'], now):
                raise ValueError('worker lease has expired')
            if task['deadline_at'] and task['deadline_at'] <= now:
                db.execute(
                    "UPDATE agent_tasks SET status='failed',updated_at=?,error=?,worker_id=NULL,lease_expires_at=NULL WHERE id=?",
                    (now, 'task deadline expired before approved action execution', task_id),
                )
                db.execute(
                    "UPDATE agent_task_tool_approvals SET status='expired',updated_at=? WHERE task_id=? AND status='approved' AND claimed_at IS NULL",
                    (now, task_id),
                )
                self._event(db, task_id, 'deadline_expired')
                return None
            pending = db.execute('SELECT status,action_json,action_digest,expires_at,claimed_at FROM agent_task_tool_approvals WHERE task_id=?', (task_id,)).fetchone()
            if pending is None or pending['status'] != 'approved' or pending['claimed_at'] is not None:
                return None
            if pending['expires_at'] <= now:
                db.execute("UPDATE agent_task_tool_approvals SET status='expired',updated_at=? WHERE task_id=?", (now, task_id))
                db.execute("UPDATE agent_tasks SET status='failed',updated_at=?,error=?,worker_id=NULL,lease_expires_at=NULL WHERE id=?", (now, 'approved tool action expired before execution', task_id))
                self._event(db, task_id, 'tool_approval_expired_before_execution')
                return None
            action = json.loads(pending['action_json'])
            encoded = json.dumps(action, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
            digest = hashlib.sha256(encoded.encode('utf-8')).hexdigest()
            if not hmac.compare_digest(digest, pending['action_digest']):
                raise ValueError('approved action snapshot integrity check failed')
            updated = db.execute("UPDATE agent_task_tool_approvals SET claimed_by=?,claimed_at=?,updated_at=? WHERE task_id=? AND status='approved' AND claimed_at IS NULL", (worker_id.strip(), now, now, task_id))
            if updated.rowcount != 1:
                return None
            self._event(db, task_id, 'tool_action_claimed', {'action_digest': digest})
            execution_id = hashlib.sha256(
                ('yuki-task-approved-execution:v1:' + task_id + ':' + digest).encode('utf-8')
            ).hexdigest()
            return {'action': action, 'action_digest': digest, 'execution_id': execution_id}

    def tool_action_recovery_metadata(self, task_id: str) -> dict[str, Any] | None:
        """Return opaque evidence needed to reconcile one claimed action.

        Raw tool arguments and worker identity are never returned. The payload
        hash is recomputed from the integrity-checked stored approval snapshot.
        """
        with self._session() as db:
            db.execute("BEGIN")
            task = db.execute("SELECT id FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            row = db.execute(
                "SELECT status,action_json,action_digest,claimed_at,completed_at FROM agent_task_tool_approvals WHERE task_id=?",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        try:
            action = json.loads(row["action_json"])
            encoded = json.dumps(action, ensure_ascii=False, allow_nan=False,
                                 sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(digest, row["action_digest"]):
                raise ValueError("approved action snapshot integrity check failed")
            if set(action) != {"kind", "tool_name", "call_id", "arguments"}:
                raise ValueError("approved action snapshot is malformed")
            execution_id = hashlib.sha256(
                ("yuki-task-approved-execution:v1:" + task_id + ":" + digest).encode("utf-8")
            ).hexdigest()
            return {
                "status": row["status"],
                "action_digest": digest,
                "execution_id": execution_id,
                "tool_name": action["tool_name"],
                "call_id": action["call_id"],
                "payload_hash": SQLiteToolExecutionLedger._payload_hash(action["arguments"]),
                "claimed": row["claimed_at"] is not None,
                "completed": row["completed_at"] is not None,
            }
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("approved action recovery metadata is invalid") from exc

    def mark_approved_tool_action_completed(self, task_id: str, worker_id: str,
                                            execution_ledger: SQLiteToolExecutionLedger) -> dict[str, Any]:
        '''Confirm completion only from the durable tool execution ledger.'''
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError('worker_id must be non-empty text')
        if not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError('execution_ledger must be a SQLiteToolExecutionLedger')
        with self._session() as db:
            db.execute('BEGIN IMMEDIATE')
            now = _stamp()
            task = db.execute('SELECT status,worker_id,lease_expires_at FROM agent_tasks WHERE id=?', (task_id,)).fetchone()
            if task is None:
                raise KeyError('task not found')
            self._verify_event_chain(db, task_id)
            if task['status'] != 'running' or task['worker_id'] != worker_id.strip():
                raise ValueError('task is not owned by this running worker')
            if _lease_expired(task['lease_expires_at'], now):
                raise ValueError('worker lease has expired')
            approval = db.execute('SELECT status,action_json,action_digest,claimed_by,claimed_at,completed_at FROM agent_task_tool_approvals WHERE task_id=?', (task_id,)).fetchone()
            if approval is None or approval['status'] != 'approved' or approval['claimed_at'] is None or approval['claimed_by'] != worker_id.strip():
                raise ValueError('approved tool action is not claimed by this worker')
            action = json.loads(approval['action_json'])
            digest = hashlib.sha256(json.dumps(action, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
            if not hmac.compare_digest(digest, approval['action_digest']):
                raise ValueError('approved action snapshot integrity check failed')
            execution_id = hashlib.sha256(('yuki-task-approved-execution:v1:' + task_id + ':' + digest).encode('utf-8')).hexdigest()
            record = execution_ledger.get(execution_id, action['call_id'])
            expected_payload_hash = execution_ledger._payload_hash(action['arguments'])
            if (record is None or record['state'] != 'completed' or record['tool_name'] != action['tool_name']
                    or not hmac.compare_digest(record['payload_hash'], expected_payload_hash)):
                raise ValueError('execution ledger does not confirm this exact tool action as completed')
            if approval['completed_at'] is None:
                now = _stamp()
                db.execute('UPDATE agent_task_tool_approvals SET completed_at=?,updated_at=? WHERE task_id=? AND claimed_by=? AND completed_at IS NULL', (now, now, task_id, worker_id.strip()))
                self._event(db, task_id, 'tool_action_execution_confirmed', {'action_digest': digest})
            return {'task_id': task_id, 'status': 'completed', 'action_digest': digest, 'execution_id': execution_id}

    def worker_should_stop(self, task_id: str, worker_id: str) -> bool:
        """Return true when this worker no longer owns an active task.

        Pass this as AgentExecutionLoop.run(cancellation_requested=...). The
        check is intentionally read-only and fails closed for missing tasks,
        cancellation, completion, lease reclamation, and ownership changes.
        """
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        with self._session() as db:
            row = db.execute(
                "SELECT status, worker_id, cancel_requested, lease_expires_at FROM agent_tasks WHERE id=?", (task_id,)
            ).fetchone()
            if row is not None:
                try:
                    self._verify_event_chain(db, task_id)
                except ValueError:
                    return True
        return (
            row is None
            or row["status"] != "running"
            or row["worker_id"] != worker_id.strip()
            or not row["lease_expires_at"]
            or _lease_expired(row["lease_expires_at"], _now())
            or bool(row["cancel_requested"])
        )

    def record_execution_event(
        self, task_id: str, worker_id: str, event: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Append a sanitized AgentExecutionLoop event to its owning task.

        Only an allow-listed event vocabulary and scalar metadata are accepted.
        Prompts, model text, tool arguments, tool results, and exception messages
        must never be copied into the task event ledger.
        """
        allowed = {
            "agent.started": {"user_chars", "tool_count"},
            "agent.stopped": {"reason", "model_turns", "tool_calls", "limit"},
            "agent.model_failed": {"error_type"},
            "agent.completed": {"model_turns", "tool_calls"},
            "agent.approvals_requested": {"count", "model_turns"},
            "agent.tools_blocked": {"reason", "proposed_calls", "model_turns"},
            "agent.tools_dispatched": {"count", "total"},
            "agent.tool_dispatch_failed": {"error_type"},
            "agent.task_plan.step_started": {"step_id", "checkpoint_version"},
            "agent.task_plan.step_completed": {"step_id", "checkpoint_version"},
        }
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        if event not in allowed:
            raise ValueError("execution_event_not_allowed")
        if details is None:
            details = {}
        if not isinstance(details, dict) or set(details) - allowed[event]:
            raise ValueError("execution_event_details_not_allowed")
        for key, value in details.items():
            if key == "step_id":
                if (
                    not isinstance(value, str) or not value or len(value) > 64
                    or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for char in value)
                ):
                    raise ValueError("execution_event_value_invalid")
            elif key in {"reason", "limit", "error_type"}:
                if not isinstance(value, str) or len(value) > 80 or not value.replace("_", "").replace(".", "").isalnum():
                    raise ValueError("execution_event_value_invalid")
            elif type(value) is not int or not 0 <= value <= 1_000_000:
                raise ValueError("execution_event_value_invalid")
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            row = db.execute(
                "SELECT status, worker_id, lease_expires_at FROM agent_tasks WHERE id=?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if row["status"] != "running" or row["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(row["lease_expires_at"], now):
                raise ValueError("worker lease has expired")
            self._event(db, task_id, event, details)

    @staticmethod
    def _validate_checkpoint(checkpoint: dict[str, Any]) -> tuple[str, str]:
        """Validate a bounded, versioned progress snapshot (never an authorization token)."""
        if not isinstance(checkpoint, dict):
            raise TypeError("checkpoint must be a JSON object")
        required = {"schema_version", "completed_step_ids", "pending_step_id", "working_state"}
        if (set(checkpoint) != required or type(checkpoint.get("schema_version")) is not int
                or checkpoint.get("schema_version") != 1):
            raise ValueError("checkpoint schema is invalid")
        completed = checkpoint["completed_step_ids"]
        pending = checkpoint["pending_step_id"]
        state = checkpoint["working_state"]
        if (not isinstance(completed, list) or len(completed) > 200
                or any(not isinstance(item, str) or not item.strip() or len(item) > 128 for item in completed)
                or len(set(completed)) != len(completed)):
            raise ValueError("checkpoint completed_step_ids are invalid")
        if pending is not None and (
            not isinstance(pending, str) or not pending.strip() or len(pending) > 128
            or pending in completed
        ):
            raise ValueError("checkpoint pending_step_id is invalid")
        if not isinstance(state, dict):
            raise ValueError("checkpoint working_state must be an object")
        plan_digest = state.get("task_plan_digest")
        if plan_digest is not None and (
            not isinstance(plan_digest, str) or re.fullmatch(r"[0-9a-f]{64}", plan_digest) is None
        ):
            raise ValueError("checkpoint task-plan identity digest is invalid")
        plan_schema = state.get("task_plan_schema_version")
        if plan_schema is not None and (type(plan_schema) is not int or plan_schema != 1):
            raise ValueError("checkpoint task-plan schema version is invalid")
        plan_completed = state.get("task_plan_completed_step_ids")
        if plan_completed is not None and (
            not isinstance(plan_completed, list) or len(plan_completed) > 200
            or any(not isinstance(item, str) or not item.strip() or len(item) > 64
                   for item in plan_completed)
            or len(set(plan_completed)) != len(plan_completed)
        ):
            raise ValueError("checkpoint task-plan completed step IDs are invalid")
        plan_results = state.get("task_plan_step_results")
        if plan_results is not None and (
            not isinstance(plan_results, dict) or len(plan_results) > 200
            or any(not isinstance(key, str) or not key.strip() or len(key) > 64
                   or not isinstance(value, dict)
                   for key, value in plan_results.items())
        ):
            raise ValueError("checkpoint task-plan step results are invalid")
        if (plan_completed or plan_results) and (
            plan_digest is None or plan_schema != 1
        ):
            raise ValueError("checkpoint task-plan progress is missing its immutable identity")
        nonce_digest = state.get("task_plan_dispatch_nonce_sha256")
        if nonce_digest is not None and (
            not isinstance(nonce_digest, str) or re.fullmatch(r"[0-9a-f]{64}", nonce_digest) is None
            or pending is None
        ):
            raise ValueError("checkpoint dispatch capability digest is invalid")
        try:
            encoded = json.dumps(checkpoint, ensure_ascii=False, allow_nan=False,
                                 sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as exc:
            raise ValueError("checkpoint must contain finite JSON-compatible values") from exc
        if len(encoded.encode("utf-8")) > 65536:
            raise ValueError("checkpoint exceeds the 65536-byte limit")
        return encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def save_checkpoint(
        self, task_id: str, worker_id: str, checkpoint: dict[str, Any],
        *, expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Persist progress with compare-and-swap; uncertain side effects cannot be checkpointed as done."""
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        if expected_version is not None and (
            isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0
        ):
            raise ValueError("expected_version must be a non-negative integer")
        encoded, digest = self._validate_checkpoint(checkpoint)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            task = db.execute(
                "SELECT status,worker_id,lease_expires_at,cancel_requested FROM agent_tasks WHERE id=?", (task_id,)
            ).fetchone()
            if task is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if task["status"] != "running" or task["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(task["lease_expires_at"], now):
                raise ValueError("worker lease has expired")
            uncertain_approval = db.execute(
                "SELECT EXISTS(SELECT 1 FROM agent_task_tool_approvals "
                "WHERE task_id=? AND claimed_at IS NOT NULL AND completed_at IS NULL)",
                (task_id,),
            ).fetchone()[0]
            if uncertain_approval:
                raise ValueError("cannot checkpoint while an approved side effect has an uncertain outcome")
            current = db.execute(
                "SELECT version,checkpoint_json,digest FROM agent_task_checkpoints WHERE task_id=?",
                (task_id,),
            ).fetchone()
            version = current["version"] if current else 0
            if expected_version is not None and expected_version != version:
                raise ValueError("checkpoint version conflict")
            if current is not None:
                current_json = current["checkpoint_json"]
                current_digest = hashlib.sha256(current_json.encode("utf-8")).hexdigest()
                if not hmac.compare_digest(current_digest, current["digest"]):
                    raise ValueError("checkpoint integrity check failed")
                current_checkpoint = json.loads(current_json)
                self._validate_checkpoint(current_checkpoint)
                if current_checkpoint["pending_step_id"] is not None:
                    raise ValueError(
                        "pending task-plan step can only be resolved through the recovery service"
                    )
            next_version = version + 1
            db.execute("""
                INSERT INTO agent_task_checkpoints(task_id,version,checkpoint_json,digest,created_at,updated_at)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(task_id) DO UPDATE SET version=excluded.version,
                    checkpoint_json=excluded.checkpoint_json,digest=excluded.digest,
                    updated_at=excluded.updated_at
            """, (task_id, next_version, encoded, digest, now, now))
            self._event(db, task_id, "checkpoint_saved", {
                "version": next_version, "digest": digest,
                "completed_steps": len(checkpoint["completed_step_ids"]),
                "has_pending_step": checkpoint["pending_step_id"] is not None,
            })
            return {
                "task_id": task_id, "version": next_version,
                "checkpoint": json.loads(encoded), "digest": digest, "updated_at": now,
            }

    def initialize_task_plan(self, task_id: str, worker_id: str, plan: dict[str, Any]) -> dict[str, Any]:
        """Pin a task's canonical plan identity before any step handler can run."""
        from core.task_plan import validate_task_plan

        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        canonical_plan = validate_task_plan(plan)
        plan_digest = hashlib.sha256(
            json.dumps(canonical_plan, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            task = db.execute(
                "SELECT status,worker_id,lease_expires_at,payload_json FROM agent_tasks WHERE id=?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if task["status"] != "running" or task["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(task["lease_expires_at"], now):
                raise ValueError("worker lease has expired")
            # Bind initialization to the immutable plan submitted with the task.
            # A valid caller-supplied plan is not sufficient authorization to
            # initialize or resume a different plan under this task ID.
            try:
                submitted_payload = json.loads(task["payload_json"])
                if not isinstance(submitted_payload, dict) or "task_plan" not in submitted_payload:
                    raise ValueError("submitted task has no task plan")
                submitted_plan = validate_task_plan(submitted_payload["task_plan"])
                submitted_digest = hashlib.sha256(
                    json.dumps(submitted_plan, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
                ).hexdigest()
            except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
                raise ValueError("submitted task plan is invalid") from exc
            if not hmac.compare_digest(plan_digest, submitted_digest):
                raise ValueError("task plan does not match the submitted task plan")
            uncertain_approval = db.execute(
                "SELECT EXISTS(SELECT 1 FROM agent_task_tool_approvals "
                "WHERE task_id=? AND claimed_at IS NOT NULL AND completed_at IS NULL)",
                (task_id,),
            ).fetchone()[0]
            if uncertain_approval:
                raise ValueError("cannot initialize a plan while an approved side effect has an uncertain outcome")
            row = db.execute(
                "SELECT version,checkpoint_json,digest FROM agent_task_checkpoints WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row is not None:
                encoded = row["checkpoint_json"]
                actual_digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
                if not hmac.compare_digest(actual_digest, row["digest"]):
                    raise ValueError("checkpoint integrity check failed")
                checkpoint = json.loads(encoded)
                self._validate_checkpoint(checkpoint)
                state = checkpoint["working_state"]
                schema_upgraded = False
                if "task_plan_schema_version" not in state:
                    if (state.get("task_plan_completed_step_ids")
                            or state.get("task_plan_step_results")):
                        raise ValueError("task checkpoint is missing its plan schema identity")
                    state["task_plan_schema_version"] = 1
                    schema_upgraded = True
                stored = state.get("task_plan_digest")
                if stored is None:
                    if state.get("task_plan_completed_step_ids"):
                        raise ValueError("task checkpoint is missing its immutable plan identity")
                    state["task_plan_digest"] = plan_digest
                elif not hmac.compare_digest(stored, plan_digest):
                    raise ValueError("task plan changed after progress was recorded")
                elif not schema_upgraded:
                    return {"task_id": task_id, "version": row["version"],
                            "checkpoint": checkpoint, "digest": row["digest"]}
                encoded, checkpoint_digest = self._validate_checkpoint(checkpoint)
                db.execute(
                    "UPDATE agent_task_checkpoints SET checkpoint_json=?,digest=?,updated_at=? WHERE task_id=?",
                    (encoded, checkpoint_digest, now, task_id),
                )
                self._event(db, task_id, "task_plan_identity_pinned", {"version": row["version"]})
                return {"task_id": task_id, "version": row["version"],
                        "checkpoint": json.loads(encoded), "digest": checkpoint_digest}
            checkpoint = {
                "schema_version": 1, "completed_step_ids": [],
                "pending_step_id": None, "working_state": {
                    "task_plan_digest": plan_digest,
                    "task_plan_schema_version": 1,
                },
            }
            encoded, checkpoint_digest = self._validate_checkpoint(checkpoint)
            db.execute(
                "INSERT INTO agent_task_checkpoints(task_id,version,checkpoint_json,digest,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (task_id, 1, encoded, checkpoint_digest, now, now),
            )
            self._event(db, task_id, "task_plan_identity_pinned", {"version": 1})
            return {"task_id": task_id, "version": 1, "checkpoint": checkpoint,
                    "digest": checkpoint_digest, "updated_at": now}

    def release_task_plan_step_for_retry(
        self, task_id: str, worker_id: str, step_id: str, *,
        expected_version: int, dispatch_nonce: str,
    ) -> dict[str, Any]:
        """Clear a pending intent only when trusted handler code explicitly declares idempotent retry safe."""
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            raise ValueError("expected_version must be a positive integer")
        if not isinstance(step_id, str) or not step_id.strip() or len(step_id) > 64:
            raise ValueError("step_id must be bounded non-empty text")
        if not isinstance(dispatch_nonce, str) or not dispatch_nonce or len(dispatch_nonce) > 128:
            raise ValueError("dispatch_nonce must be bounded non-empty text")
        nonce_digest = hashlib.sha256(dispatch_nonce.encode("utf-8")).hexdigest()
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            task = db.execute(
                "SELECT status,worker_id,lease_expires_at FROM agent_tasks WHERE id=?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if task["status"] != "running" or task["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(task["lease_expires_at"], now):
                raise ValueError("worker lease has expired")
            row = db.execute(
                "SELECT version,checkpoint_json,digest FROM agent_task_checkpoints WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row is None or row["version"] != expected_version:
                raise ValueError("checkpoint version conflict")
            if not hmac.compare_digest(
                hashlib.sha256(row["checkpoint_json"].encode("utf-8")).hexdigest(), row["digest"]
            ):
                raise ValueError("checkpoint integrity check failed")
            checkpoint = json.loads(row["checkpoint_json"])
            self._validate_checkpoint(checkpoint)
            stored_nonce = checkpoint["working_state"].get("task_plan_dispatch_nonce_sha256")
            if (checkpoint["pending_step_id"] != step_id
                    or not isinstance(stored_nonce, str)
                    or not hmac.compare_digest(stored_nonce, nonce_digest)):
                raise ValueError("retry does not match the durable task-plan dispatch intent")
            updated = json.loads(json.dumps(checkpoint, ensure_ascii=False, sort_keys=True))
            updated["pending_step_id"] = None
            updated["working_state"].pop("task_plan_dispatch_nonce_sha256", None)
            encoded, digest = self._validate_checkpoint(updated)
            next_version = expected_version + 1
            db.execute(
                "UPDATE agent_task_checkpoints SET version=?,checkpoint_json=?,digest=?,updated_at=? "
                "WHERE task_id=? AND version=? AND EXISTS (SELECT 1 FROM agent_tasks "
                "WHERE id=? AND status='running' AND worker_id=? AND lease_expires_at IS NOT NULL "
                "AND julianday(lease_expires_at)>julianday(?))",
                (next_version, encoded, digest, now, task_id, expected_version,
                 task_id, worker_id.strip(), now),
            )
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise ValueError("task lease or checkpoint changed before retry release")
            self._event(db, task_id, "task_plan_step_retry_scheduled", {
                "step_id": step_id, "version": next_version,
            })
            return {"task_id": task_id, "version": next_version,
                    "checkpoint": updated, "digest": digest, "updated_at": now}

    def complete_task_plan_step(
        self, task_id: str, worker_id: str, plan: dict[str, Any], step_id: str,
        *, expected_version: int, dispatch_nonce: str,
        step_result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically commit one confirmed handler result and its checkpoint."""
        from core.task_plan import advance_task_plan_checkpoint, validate_task_plan
        from core.task_plan_results import validate_step_result_record

        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer")
        canonical_plan = validate_task_plan(plan)
        if not isinstance(step_id, str) or not step_id.strip() or len(step_id) > 64:
            raise ValueError("step_id must be bounded non-empty text")
        if not isinstance(dispatch_nonce, str) or not dispatch_nonce or len(dispatch_nonce) > 128:
            raise ValueError("dispatch_nonce must be bounded non-empty text")
        if not isinstance(step_result, dict):
            raise TypeError("step_result must be a provenance-bound result record")
        try:
            result_json = json.dumps(step_result, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("step_result must contain finite JSON values") from exc
        if len(result_json.encode("utf-8")) > 16384:
            raise ValueError("step_result exceeds the configured size limit")
        step_result = json.loads(result_json)
        dispatch_nonce_digest = hashlib.sha256(dispatch_nonce.encode("utf-8")).hexdigest()
        plan_digest = hashlib.sha256(
            json.dumps(canonical_plan, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()

        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            task = db.execute(
                "SELECT status,worker_id,lease_expires_at,payload_json FROM agent_tasks WHERE id=?",
                (task_id,),
            ).fetchone()
            if task is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if task["status"] != "running" or task["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(task["lease_expires_at"], now):
                raise ValueError("worker lease has expired")
            try:
                payload = json.loads(task["payload_json"])
                submitted_plan = validate_task_plan(payload["task_plan"])
                submitted_digest = hashlib.sha256(
                    json.dumps(submitted_plan, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
                ).hexdigest()
            except (KeyError, TypeError, ValueError, UnicodeError, RecursionError) as exc:
                raise ValueError("submitted task plan is invalid") from exc
            if not hmac.compare_digest(plan_digest, submitted_digest):
                raise ValueError("task plan does not match the immutable submitted plan")

            uncertain_approval = db.execute(
                "SELECT EXISTS(SELECT 1 FROM agent_task_tool_approvals "
                "WHERE task_id=? AND claimed_at IS NOT NULL AND completed_at IS NULL)",
                (task_id,),
            ).fetchone()[0]
            if uncertain_approval:
                raise ValueError("cannot checkpoint while an approved side effect has an uncertain outcome")
            row = db.execute(
                "SELECT version,checkpoint_json,digest FROM agent_task_checkpoints WHERE task_id=?",
                (task_id,),
            ).fetchone()
            version = row["version"] if row else 0
            if version != expected_version:
                raise ValueError("checkpoint version conflict")
            if row is None:
                raise ValueError("task-plan dispatch intent is missing")
            encoded_current = row["checkpoint_json"]
            digest_current = hashlib.sha256(encoded_current.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(digest_current, row["digest"]):
                raise ValueError("checkpoint integrity check failed")
            current = json.loads(encoded_current)
            self._validate_checkpoint(current)
            if current["pending_step_id"] != step_id:
                raise ValueError("task step completion does not match the durable pending step")
            stored_nonce_digest = current["working_state"].get("task_plan_dispatch_nonce_sha256")
            if (not isinstance(stored_nonce_digest, str)
                    or not hmac.compare_digest(stored_nonce_digest, dispatch_nonce_digest)):
                raise ValueError("task step dispatch capability is invalid or expired")
            stored_plan_digest = current["working_state"].get("task_plan_digest")
            if not isinstance(stored_plan_digest, str) or not hmac.compare_digest(stored_plan_digest, plan_digest):
                raise ValueError("task plan identity mismatch")

            validated_result = validate_step_result_record(
                step_result, task_id=task_id, step_id=step_id,
                plan_digest=plan_digest,
            )
            if validated_result["provenance"].get("origin") != "handler_execution":
                raise ValueError("task step result is not from trusted handler execution")
            updated = advance_task_plan_checkpoint(canonical_plan, current, step_id)
            updated["working_state"].pop("task_plan_dispatch_nonce_sha256", None)
            results = updated["working_state"].setdefault("task_plan_step_results", {})
            if not isinstance(results, dict) or step_id in results:
                raise ValueError("task step result already exists or is malformed")
            results[step_id] = validated_result
            encoded, digest = self._validate_checkpoint(updated)
            # A long handler may consume the lease after the initial preflight.
            # Recheck at the commit boundary and fence the checkpoint UPDATE
            # against the authoritative task row in the same transaction.
            release_checked_at = _stamp()
            if _lease_expired(task["lease_expires_at"], release_checked_at):
                raise ValueError("worker lease expired before task-plan checkpoint commit")
            next_version = version + 1
            db.execute("""
                UPDATE agent_task_checkpoints
                SET version=?,checkpoint_json=?,digest=?,updated_at=?
                WHERE task_id=? AND version=?
                  AND EXISTS (
                      SELECT 1 FROM agent_tasks
                      WHERE id=? AND status='running' AND worker_id=?
                        AND lease_expires_at IS NOT NULL
                        AND julianday(lease_expires_at)>julianday(?)
                  )
            """, (next_version, encoded, digest, release_checked_at, task_id, version,
                  task_id, worker_id.strip(), release_checked_at))
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise ValueError("task lease or checkpoint changed before commit")
            remaining = len(canonical_plan["steps"]) - len(
                updated["working_state"]["task_plan_completed_step_ids"]
            )
            self._event(db, task_id, "task_plan_step_completed", {
                "step_id": step_id, "version": next_version, "remaining_steps": remaining,
                "task_lease_released_at": release_checked_at,
            })
            return {
                "task_id": task_id, "version": next_version,
                "checkpoint": json.loads(encoded), "digest": digest,
                "updated_at": release_checked_at,
            }

    def claim_task_plan_recovery(
        self, task_id: str, worker_id: str, *, expected_version: int,
        step_id: str, actor_id: str, lease_seconds: int = 300,
    ) -> dict[str, Any]:
        """Acquire a short recovery lease without consuming a normal task attempt."""
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200:
            raise ValueError("worker_id must be non-empty text of at most 200 characters")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 128:
            raise ValueError("actor_id must be bounded authenticated identity text")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            raise ValueError("expected_version must be a positive integer")
        if not isinstance(step_id, str) or not step_id.strip() or len(step_id) > 128:
            raise ValueError("step_id must be bounded non-empty text")
        lease_seconds = _positive_int(lease_seconds, "lease_seconds", maximum=3600)
        # Recovery worker labels are operator-supplied metadata, not lease
        # credentials. Fence every recovery claim with a fresh opaque identity,
        # just like ordinary TaskWorkerCoordinator claims.
        lease_worker_id = worker_id.strip()[:160] + ":" + secrets.token_urlsafe(24)
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _now()
            now_text = _stamp(now)
            lease = _stamp(now + timedelta(seconds=lease_seconds))
            task = db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise KeyError("task not found")
            event_integrity = self._verify_event_chain(db, task_id)
            if event_integrity["integrity_status"] != "verified":
                raise ValueError("task event history is legacy-unverified; recovery is blocked")
            if not task["approved"] or task["awaiting_tool_approval"]:
                raise ValueError("task is not approved and ready for recovery")
            # Recovery is outcome reconciliation, not task execution. Even after
            # the deadline, an operator must establish whether the interrupted
            # side effect happened; resolution will leave the task failed (or
            # cancelled) and never requeue it for execution.
            if task["status"] == "running":
                if not _lease_expired(task["lease_expires_at"], now_text):
                    raise ValueError("task still has an active worker lease")
            elif task["status"] not in {"queued", "failed"}:
                raise ValueError("task is not eligible for task-plan recovery")
            elif task["status"] == "queued" and (
                not task["approved"] or task["awaiting_tool_approval"]
            ):
                raise ValueError("task is not approved and ready for recovery")
            approval = db.execute(
                "SELECT claimed_at,completed_at FROM agent_task_tool_approvals WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if approval is not None and approval["claimed_at"] is not None and approval["completed_at"] is None:
                raise ValueError("approved tool outcome requires its dedicated recovery workflow")
            checkpoint_row = db.execute(
                "SELECT version,checkpoint_json,digest FROM agent_task_checkpoints WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if checkpoint_row is None or checkpoint_row["version"] != expected_version:
                raise ValueError("checkpoint version conflict")
            encoded = checkpoint_row["checkpoint_json"]
            digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(digest, checkpoint_row["digest"]):
                raise ValueError("checkpoint integrity check failed")
            checkpoint = json.loads(encoded)
            self._validate_checkpoint(checkpoint)
            if checkpoint["pending_step_id"] != step_id:
                raise ValueError("recovery step does not match the durable pending step")
            payload = json.loads(task["payload_json"])
            if not isinstance(payload, dict) or "task_plan" not in payload:
                raise ValueError("task recovery task has no submitted plan")
            from core.task_plan import ready_task_steps, validate_task_plan
            canonical_plan = validate_task_plan(payload["task_plan"])
            expected_plan_digest = hashlib.sha256(
                json.dumps(canonical_plan, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest()
            plan_digest = checkpoint["working_state"].get("task_plan_digest")
            if (not isinstance(plan_digest, str)
                    or re.fullmatch(r"[0-9a-f]{64}", plan_digest) is None
                    or not hmac.compare_digest(plan_digest, expected_plan_digest)):
                raise ValueError("pending task-plan checkpoint identity is invalid")
            ready = ready_task_steps(
                canonical_plan,
                checkpoint["working_state"].get("task_plan_completed_step_ids", []),
            )
            if not any(item["id"] == step_id for item in ready):
                raise ValueError("pending recovery step is not dependency-ready")
            updated = db.execute(
                """UPDATE agent_tasks SET status='running',worker_id=?,lease_expires_at=?,
                   updated_at=?,error=NULL WHERE id=? AND status=?""",
                (lease_worker_id, lease, now_text, task_id, task["status"]),
            )
            if updated.rowcount != 1:
                raise ValueError("task recovery claim changed concurrently")
            self._event(db, task_id, "task_plan_recovery_claimed", {
                "worker_id": lease_worker_id, "worker_label": worker_id.strip()[:160], "actor_id": actor_id.strip(),
                "checkpoint_version": expected_version, "step_id": step_id,
            })
            claimed = db.execute("SELECT * FROM agent_tasks WHERE id=?", (task_id,)).fetchone()
            return self._decode(claimed, include_memory_scope=True)

    def resolve_task_plan_step_recovery(
        self, task_id: str, worker_id: str, plan: dict[str, Any], step_id: str,
        *, expected_version: int, resolution: str, resolution_reference: str,
        actor_id: str, step_result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Resolve a pending step from an authenticated recovery workflow.

        The caller must independently establish the external outcome. This
        method enforces the current worker lease, immutable plan identity,
        pending-step identity, checkpoint CAS, and an audit reference. It does
        not verify external systems or grant operator permissions by itself.
        """
        from core.task_plan import advance_task_plan_checkpoint, ready_task_steps, validate_task_plan
        from core.task_plan_results import validate_step_result_record

        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 128:
            raise ValueError("actor_id must be bounded authenticated identity text")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 1:
            raise ValueError("expected_version must be a positive integer")
        canonical_plan = validate_task_plan(plan)
        if not isinstance(step_id, str) or not step_id.strip() or len(step_id) > 64:
            raise ValueError("step_id must be bounded non-empty text")
        if not isinstance(resolution, str) or resolution not in {"confirmed_completed", "confirmed_not_executed"}:
            raise ValueError("recovery resolution is invalid")
        if (not isinstance(resolution_reference, str) or not resolution_reference.strip()
                or len(resolution_reference) > 160
                or any(ord(char) < 32 for char in resolution_reference)):
            raise ValueError("resolution_reference must be bounded non-empty text")
        if resolution == "confirmed_completed":
            if not isinstance(step_result, dict):
                raise ValueError("confirmed completion requires a verified step_result object")
        elif step_result is not None:
            raise ValueError("not-executed resolution cannot include a step_result")
        if step_result is not None:
            try:
                result_json = json.dumps(step_result, ensure_ascii=False, sort_keys=True,
                                         separators=(",", ":"), allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ValueError("step_result must contain finite JSON values") from exc
            if len(result_json.encode("utf-8")) > 16384:
                raise ValueError("step_result exceeds the configured size limit")
            step_result = json.loads(result_json)

        plan_digest = hashlib.sha256(
            json.dumps(canonical_plan, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            now = _stamp()
            task = db.execute(
                "SELECT status,worker_id,lease_expires_at,cancel_requested,deadline_at,payload_json FROM agent_tasks WHERE id=?", (task_id,)
            ).fetchone()
            if task is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if task["status"] != "running" or task["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(task["lease_expires_at"], now):
                raise ValueError("worker lease has expired")
            uncertain_approval = db.execute(
                "SELECT EXISTS(SELECT 1 FROM agent_task_tool_approvals "
                "WHERE task_id=? AND claimed_at IS NOT NULL AND completed_at IS NULL)",
                (task_id,),
            ).fetchone()[0]
            if uncertain_approval:
                raise ValueError("cannot resolve task plan while an approved tool outcome is uncertain")
            row = db.execute(
                "SELECT version,checkpoint_json,digest FROM agent_task_checkpoints WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row is None or row["version"] != expected_version:
                raise ValueError("checkpoint version conflict")
            encoded_current = row["checkpoint_json"]
            digest_current = hashlib.sha256(encoded_current.encode("utf-8")).hexdigest()
            if not hmac.compare_digest(digest_current, row["digest"]):
                raise ValueError("checkpoint integrity check failed")
            current = json.loads(encoded_current)
            self._validate_checkpoint(current)
            if current["pending_step_id"] != step_id:
                raise ValueError("recovery step does not match the durable pending step")
            payload = json.loads(task["payload_json"])
            if not isinstance(payload, dict) or "task_plan" not in payload:
                raise ValueError("task recovery task has no submitted plan")
            submitted_plan = validate_task_plan(payload["task_plan"])
            submitted_plan_digest = hashlib.sha256(
                json.dumps(submitted_plan, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
            ).hexdigest()
            if not hmac.compare_digest(plan_digest, submitted_plan_digest):
                raise ValueError("recovery plan does not match the submitted task plan")
            stored_plan_digest = current["working_state"].get("task_plan_digest")
            if not isinstance(stored_plan_digest, str) or not hmac.compare_digest(stored_plan_digest, submitted_plan_digest):
                raise ValueError("task plan identity mismatch during recovery")
            ready = ready_task_steps(
                canonical_plan, current["working_state"].get("task_plan_completed_step_ids", [])
            )
            if not any(item["id"] == step_id for item in ready):
                raise ValueError("pending recovery step is not dependency-ready")
            if resolution == "confirmed_completed":
                validated_result = validate_step_result_record(
                    step_result, task_id=task_id, step_id=step_id,
                    plan_digest=plan_digest,
                )
                provenance = validated_result["provenance"]
                if provenance.get("origin") != "operator_recovery":
                    raise ValueError("recovered task result lacks operator recovery provenance")
                if (provenance.get("actor_id") != actor_id.strip()
                        or provenance.get("resolution_reference") != resolution_reference):
                    raise ValueError("recovered task result provenance does not match the audit operation")
                step_result = validated_result
                updated = advance_task_plan_checkpoint(canonical_plan, current, step_id)
                updated["working_state"].pop("task_plan_dispatch_nonce_sha256", None)
                results = updated["working_state"].setdefault("task_plan_step_results", {})
                if not isinstance(results, dict) or step_id in results:
                    raise ValueError("task step result already exists or is malformed")
                results[step_id] = step_result
                event = "task_plan_step_recovery_completed"
            else:
                updated = dict(current)
                updated["pending_step_id"] = None
                updated["working_state"] = dict(current["working_state"])
                updated["working_state"].pop("task_plan_dispatch_nonce_sha256", None)
                event = "task_plan_step_recovery_not_executed"
            encoded, digest = self._validate_checkpoint(updated)
            next_version = row["version"] + 1
            updated_row = db.execute(
                "UPDATE agent_task_checkpoints SET version=?,checkpoint_json=?,digest=?,updated_at=? "
                "WHERE task_id=? AND version=?",
                (next_version, encoded, digest, now, task_id, row["version"]),
            )
            if updated_row.rowcount != 1:
                raise ValueError("checkpoint version conflict")
            # Decide the post-recovery state at the lease-release boundary,
            # not at transaction entry: reconciliation itself may consume the
            # remaining task deadline.
            release_checked_at = _stamp()
            deadline = _parse_aware_timestamp(task["deadline_at"])
            deadline_expired = (
                task["deadline_at"] is not None
                and (deadline is None or deadline <= datetime.fromisoformat(release_checked_at))
            )
            next_status = (
                "cancelled" if task["cancel_requested"] else
                "failed" if deadline_expired else "queued"
            )
            next_error = (
                "cancelled by request" if next_status == "cancelled" else
                "task deadline expired during recovery" if next_status == "failed" else None
            )
            if _lease_expired(task["lease_expires_at"], release_checked_at):
                raise ValueError("worker lease expired before recovery could be committed")
            released = db.execute(
                """UPDATE agent_tasks SET status=?,worker_id=NULL,lease_expires_at=NULL,
                   updated_at=?,error=? WHERE id=? AND status='running' AND worker_id=?
                     AND lease_expires_at IS NOT NULL
                     AND julianday(lease_expires_at)>julianday(?)""",
                (next_status, release_checked_at, next_error, task_id,
                 worker_id.strip(), release_checked_at),
            )
            if released.rowcount != 1:
                raise ValueError("task recovery lease changed during resolution")
            recovered_result_digest = None
            if resolution == "confirmed_completed":
                recovered_result_digest = hashlib.sha256(
                    json.dumps(step_result, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
                ).hexdigest()
            self._event(db, task_id, event, {
                "step_id": step_id, "version": next_version,
                "previous_version": row["version"],
                "plan_digest": plan_digest,
                "checkpoint_digest": digest,
                "result_sha256": recovered_result_digest,
                "recovery_resolution": resolution,
                "actor_id": actor_id.strip(),
                "resolution_reference": resolution_reference,
                "next_task_status": next_status,
                "task_lease_released_at": release_checked_at,
            })
            return {
                "task_id": task_id, "version": next_version,
                "checkpoint": json.loads(encoded), "digest": digest, "updated_at": now,
            }

    def get_checkpoint(self, task_id: str, worker_id: str) -> dict[str, Any] | None:
        """Read the latest checkpoint only while holding the task's current worker lease."""
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id must be non-empty text")
        with self._session() as db:
            task = db.execute(
                "SELECT status,worker_id,lease_expires_at FROM agent_tasks WHERE id=?", (task_id,)
            ).fetchone()
            if task is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            if task["status"] != "running" or task["worker_id"] != worker_id.strip():
                raise ValueError("task is not owned by this running worker")
            if _lease_expired(task["lease_expires_at"], _now()):
                raise ValueError("worker lease has expired")
            row = db.execute(
                "SELECT version,checkpoint_json,digest,updated_at FROM agent_task_checkpoints WHERE task_id=?",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        encoded = row["checkpoint_json"]
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(digest, row["digest"]):
            raise ValueError("checkpoint integrity check failed")
        checkpoint = json.loads(encoded)
        self._validate_checkpoint(checkpoint)
        return {
            "task_id": task_id, "version": row["version"],
            "checkpoint": checkpoint, "digest": digest, "updated_at": row["updated_at"],
        }

    def list_task_plan_recovery_candidates(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """List pending task-plan dispatches for trusted operator reconciliation.

        This is a read-only, bounded inventory. It deliberately omits payloads,
        owner/session hashes, handler data, and checkpoint result contents.
        """
        limit = _positive_int(limit, "limit", maximum=1000)
        now = _stamp()
        with self._session() as db:
            db.execute("BEGIN")
            rows = db.execute(
                """SELECT t.id,t.status,t.worker_id,t.lease_expires_at,
                          CASE WHEN length(CAST(t.payload_json AS BLOB)) <= 1048576
                               THEN t.payload_json ELSE NULL END AS bounded_payload_json,
                          c.version,
                          CASE WHEN length(CAST(c.checkpoint_json AS BLOB)) <= 65536
                               THEN c.checkpoint_json ELSE NULL END AS bounded_checkpoint_json,
                          c.digest,c.updated_at
                   FROM agent_tasks t
                   JOIN agent_task_checkpoints c ON c.task_id=t.id
                   WHERE t.status NOT IN ('succeeded','cancelled')
                   ORDER BY c.updated_at,t.id LIMIT ?""",
                (limit,),
            ).fetchall()
            verified_rows = []
            for row in rows:
                try:
                    self._verify_event_chain(db, row["id"])
                    verified_rows.append((row, True))
                except ValueError:
                    verified_rows.append((row, False))
        candidates = []
        for row, event_chain_valid in verified_rows:
            lease_expires_at = row["lease_expires_at"]
            base = {
                "task_id": row["id"],
                "task_status": row["status"],
                "worker_id": row["worker_id"],
                "lease_expires_at": lease_expires_at,
                "lease_expired": _lease_expired(lease_expires_at, now),
                "checkpoint_version": row["version"],
                "checkpoint_updated_at": row["updated_at"],
            }
            try:
                if not event_chain_valid:
                    raise ValueError("task event chain integrity check failed")
                encoded = row["bounded_checkpoint_json"]
                payload_json = row["bounded_payload_json"]
                if not isinstance(encoded, str) or not isinstance(payload_json, str):
                    raise ValueError("recovery record exceeds the inventory size limit")
                digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
                if not hmac.compare_digest(digest, row["digest"]):
                    raise ValueError("checkpoint digest mismatch")
                checkpoint = json.loads(encoded)
                self._validate_checkpoint(checkpoint)
                payload = json.loads(payload_json)
                if not isinstance(payload, dict) or "task_plan" not in payload:
                    raise ValueError("recovery task has no submitted task plan")
                from core.task_plan import validate_task_plan
                canonical_plan = validate_task_plan(payload["task_plan"])
                expected_plan_digest = hashlib.sha256(
                    json.dumps(canonical_plan, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
                ).hexdigest()
                step_id = checkpoint.get("pending_step_id")
                working_state = checkpoint.get("working_state", {})
                plan_digest = working_state.get("task_plan_digest")
                if (not isinstance(plan_digest, str)
                        or re.fullmatch(r"[0-9a-f]{64}", plan_digest) is None
                        or not hmac.compare_digest(plan_digest, expected_plan_digest)):
                    raise ValueError("pending task-plan checkpoint identity is invalid")
                if step_id is None:
                    if "task_plan_dispatch_nonce_sha256" in working_state:
                        raise ValueError("dispatch capability exists without a pending step")
                    continue
            except (TypeError, ValueError, KeyError, UnicodeError, RecursionError):
                # Inventory is a review surface, not a repair path. Surface a
                # sanitized integrity marker without exposing corrupt bytes.
                candidates.append({**base, "integrity_status": "invalid",
                                   "pending_step_id": None, "plan_digest": None})
                continue
            candidates.append({**base, "integrity_status": "valid",
                               "pending_step_id": step_id, "plan_digest": plan_digest})
        return candidates


    def claim_task_event_anchors(
        self, *, claim_token: str, limit: int = 100,
        lease_seconds: int = 300, now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Atomically lease pending anchors so concurrent archivers cannot duplicate work."""
        if not isinstance(claim_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", claim_token):
            raise ValueError("task_event_anchor_claim_token_invalid")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 30 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 30 and 3600")
        current = now or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("task_event_anchor_claim_time_must_be_timezone_aware")
        current = current.astimezone(timezone.utc)
        stamp = current.isoformat()
        expires = (current + timedelta(seconds=lease_seconds)).isoformat()
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT o.event_sequence,o.task_id FROM agent_task_event_anchor_outbox o "
                "JOIN agent_task_event_chain_state s ON s.task_id=o.task_id "
                "WHERE o.status='pending' AND s.integrity_status='verified' "
                "AND (o.claim_token IS NULL OR o.claim_expires_at<=?) "
                "AND (o.next_attempt_at IS NULL OR o.next_attempt_at<=?) "
                "ORDER BY o.event_sequence LIMIT ?",
                (stamp, stamp, limit),
            ).fetchall()
            claimed = []
            for row in rows:
                self._verify_event_chain(db, row["task_id"])
                changed = db.execute(
                    "UPDATE agent_task_event_anchor_outbox SET claim_token=?,claim_expires_at=?,"
                    "attempts=attempts+1 WHERE event_sequence=? AND status='pending' "
                    "AND (claim_token IS NULL OR claim_expires_at<=?)",
                    (claim_token, expires, row["event_sequence"], stamp),
                ).rowcount
                if changed == 1:
                    claimed.append(row["event_sequence"])
            if not claimed:
                return []
            placeholders = ",".join("?" for _ in claimed)
            result = db.execute(
                "SELECT o.event_sequence,o.task_id,o.chain_version,o.previous_hash,o.event_hash,"
                "o.created_at,e.at,e.event,e.details_json "
                "FROM agent_task_event_anchor_outbox o "
                "JOIN agent_task_event_chain_state s ON s.task_id=o.task_id "
                "JOIN agent_task_events e ON e.sequence=o.event_sequence "
                f"WHERE o.event_sequence IN ({placeholders}) AND o.claim_token=? "
                "AND s.integrity_status='verified' ORDER BY o.event_sequence",
                (*claimed, claim_token),
            ).fetchall()
            return [
                {
                    "event_sequence": row["event_sequence"], "task_id": row["task_id"],
                    "chain_version": row["chain_version"], "previous_hash": row["previous_hash"],
                    "event_hash": row["event_hash"], "created_at": row["created_at"],
                    "at": row["at"], "event": row["event"],
                    "details": json.loads(row["details_json"]),
                }
                for row in result
            ]

    def release_task_event_anchor_claim(self, *, event_sequence: int, claim_token: str) -> bool:
        """Release a failed worker's claim; expired claims are also safely reclaimable."""
        if isinstance(event_sequence, bool) or not isinstance(event_sequence, int) or event_sequence < 1:
            raise ValueError("event_sequence_invalid")
        if not isinstance(claim_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", claim_token):
            raise ValueError("task_event_anchor_claim_token_invalid")
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT attempts FROM agent_task_event_anchor_outbox "
                "WHERE event_sequence=? AND status='pending' AND claim_token=?",
                (event_sequence, claim_token),
            ).fetchone()
            if row is None:
                return False
            delay_seconds = min(3600, 2 ** min(max(row["attempts"], 1), 12))
            retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay_seconds)).isoformat()
            changed = db.execute(
                "UPDATE agent_task_event_anchor_outbox SET claim_token=NULL,claim_expires_at=NULL,"
                "next_attempt_at=? WHERE event_sequence=? AND status='pending' AND claim_token=?",
                (retry_at, event_sequence, claim_token),
            ).rowcount
            return changed == 1

    def pending_task_event_anchors(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Return verified-chain event anchors awaiting external archival."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000")
        with self._session() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT o.event_sequence,o.task_id,o.chain_version,o.previous_hash,o.event_hash,"
                "o.created_at,e.at,e.event,e.details_json "
                "FROM agent_task_event_anchor_outbox o "
                "JOIN agent_task_event_chain_state s ON s.task_id=o.task_id "
                "JOIN agent_task_events e ON e.sequence=o.event_sequence "
                "WHERE o.status='pending' AND s.integrity_status='verified' "
                "ORDER BY o.event_sequence LIMIT ?",
                (limit,),
            ).fetchall()
            task_ids = sorted({row["task_id"] for row in rows})
            for task_id in task_ids:
                self._verify_event_chain(db, task_id)
            return [
                {
                    "event_sequence": row["event_sequence"],
                    "task_id": row["task_id"],
                    "chain_version": row["chain_version"],
                    "previous_hash": row["previous_hash"],
                    "event_hash": row["event_hash"],
                    "created_at": row["created_at"],
                    "at": row["at"],
                    "event": row["event"],
                    "details": json.loads(row["details_json"]),
                }
                for row in rows
            ]

    def mark_task_event_anchor_archived(
        self, *, event_sequence: int, expected_event_hash: str, receipt: dict[str, Any],
        claim_token: str,
    ) -> dict[str, Any]:
        """Persist an independently verified immutable-archive receipt using CAS."""
        if isinstance(event_sequence, bool) or not isinstance(event_sequence, int) or event_sequence < 1:
            raise ValueError("event_sequence_invalid")
        if not isinstance(expected_event_hash, str) or re.fullmatch(r"[a-f0-9]{64}", expected_event_hash) is None:
            raise ValueError("event_hash_invalid")
        if not isinstance(claim_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", claim_token):
            raise ValueError("task_event_anchor_claim_token_invalid")
        if not isinstance(receipt, dict):
            raise TypeError("archive_receipt_invalid")
        required = {
            "object_key", "version_id", "content_sha256", "key_id",
            "signature", "retention_until", "archived_at",
        }
        if set(receipt) != required:
            raise ValueError("archive_receipt_fields_invalid")
        for key in ("object_key", "version_id", "key_id", "signature", "retention_until", "archived_at"):
            if not isinstance(receipt[key], str) or not receipt[key].strip() or len(receipt[key]) > 2048:
                raise ValueError("archive_receipt_value_invalid")
        if re.fullmatch(r"[a-f0-9]{64}", receipt["content_sha256"] or "") is None:
            raise ValueError("archive_receipt_digest_invalid")
        encoded = json.dumps(
            receipt, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"),
        )
        if len(encoded.encode("utf-8")) > 16384:
            raise ValueError("archive_receipt_too_large")
        with self._session() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT o.task_id,o.event_hash,o.status,s.integrity_status "
                "FROM agent_task_event_anchor_outbox o "
                "JOIN agent_task_event_chain_state s ON s.task_id=o.task_id "
                "WHERE o.event_sequence=?",
                (event_sequence,),
            ).fetchone()
            if row is None:
                raise KeyError("task event anchor not found")
            self._verify_event_chain(db, row["task_id"])
            if row["integrity_status"] != "verified":
                raise ValueError("task_event_chain_not_verified")
            if not hmac.compare_digest(row["event_hash"], expected_event_hash):
                raise ValueError("task_event_anchor_hash_conflict")
            if row["status"] == "archived":
                existing = db.execute(
                    "SELECT receipt_json FROM agent_task_event_anchor_outbox WHERE event_sequence=?",
                    (event_sequence,),
                ).fetchone()["receipt_json"]
                if existing != encoded:
                    raise ValueError("task_event_anchor_receipt_conflict")
                return {"event_sequence": event_sequence, "status": "archived", "receipt": receipt}
            if row["status"] != "pending":
                raise ValueError("task_event_anchor_not_pending")
            db.execute(
                "UPDATE agent_task_event_anchor_outbox SET status='archived',archived_at=?,receipt_json=?,"
                "claim_token=NULL,claim_expires_at=NULL "
                "WHERE event_sequence=? AND status='pending' AND event_hash=? AND claim_token=?",
                (receipt["archived_at"], encoded, event_sequence, expected_event_hash, claim_token),
            )
            if db.execute("SELECT changes()").fetchone()[0] != 1:
                raise ValueError("task_event_anchor_claim_conflict")
            return {"event_sequence": event_sequence, "status": "archived", "receipt": receipt}

    def task_event_anchor_status(self, *, task_id: str | None = None) -> dict[str, Any]:
        """Summarize durable external-anchor work without treating pending as archived."""
        with self._session() as db:
            if task_id is not None and db.execute(
                "SELECT 1 FROM agent_tasks WHERE id=?", (task_id,),
            ).fetchone() is None:
                raise KeyError("task not found")
            query = (
                "SELECT status,COUNT(*) AS count FROM agent_task_event_anchor_outbox "
                + ("WHERE task_id=? " if task_id is not None else "")
                + "GROUP BY status"
            )
            rows = db.execute(query, (task_id,) if task_id is not None else ()).fetchall()
            counts = {name: 0 for name in ("pending", "blocked_legacy", "archived")}
            counts.update({row["status"]: row["count"] for row in rows})
            return {"task_id": task_id, "counts": counts, "total": sum(counts.values())}

    def events(self, task_id: str) -> list[dict[str, Any]]:
        with self._session() as db:
            if db.execute("SELECT 1 FROM agent_tasks WHERE id=?", (task_id,)).fetchone() is None:
                raise KeyError("task not found")
            self._verify_event_chain(db, task_id)
            rows = db.execute(
                "SELECT sequence,task_id,at,event,details_json,chain_version,previous_hash,event_hash "
                "FROM agent_task_events WHERE task_id=? ORDER BY sequence",
                (task_id,),
            ).fetchall()
            return [
                {**dict(row), "details": json.loads(row["details_json"])}
                for row in rows
            ]

    def event_chain_status(self, task_id: str) -> dict[str, Any]:
        with self._session() as db:
            if db.execute("SELECT 1 FROM agent_tasks WHERE id=?", (task_id,)).fetchone() is None:
                raise KeyError("task not found")
            return self._verify_event_chain(db, task_id)
