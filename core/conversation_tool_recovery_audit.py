"""Append-only, metadata-only audit journal for conversation tool recovery."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import sqlite3

from core.sqlite_file_security import prepare_private_sqlite_path

_ZERO_HASH = "0" * 64
_HEX64 = re.compile(r"^[a-f0-9]{64}$")
_DECISIONS = frozenset({"executed", "not_executed", "unresolved"})


class ConversationToolRecoveryAuditError(RuntimeError):
    """Raised when recovery audit integrity or optimistic concurrency fails."""


class SQLiteConversationToolRecoveryAuditLog:
    """Global hash-chained journal; stores hashes, never raw reasons or tool payloads."""

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS conversation_tool_recovery_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id TEXT NOT NULL,
                conversation_id TEXT NOT NULL,
                request_id TEXT NOT NULL,
                execution_id TEXT NOT NULL,
                call_id TEXT NOT NULL,
                action_digest TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                actor_hash TEXT NOT NULL,
                decision TEXT NOT NULL CHECK(decision IN ('executed','not_executed','unresolved')),
                reason_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_conversation_tool_recovery_scope
                ON conversation_tool_recovery_events(owner_id,conversation_id,event_id)""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_conversation_tool_recovery_call
                ON conversation_tool_recovery_events(execution_id,call_id,event_id)""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8", errors="strict")).hexdigest()

    @staticmethod
    def _hash(fields: dict) -> str:
        encoded = json.dumps(fields, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8", errors="strict")
        return hashlib.sha256(encoded).hexdigest()

    @classmethod
    def _verify_chain_db(cls, db) -> bool:
        rows = db.execute("""SELECT owner_id,conversation_id,request_id,execution_id,
            call_id,action_digest,tool_name,actor_hash,decision,reason_hash,created_at,
            previous_hash,event_hash FROM conversation_tool_recovery_events ORDER BY event_id""").fetchall()
        previous = _ZERO_HASH
        for row in rows:
            (owner, conversation, request, execution, call, action, tool, actor,
             decision, reason_hash, created, stored_previous, stored_hash) = row
            if not isinstance(stored_previous, str) or not hmac.compare_digest(stored_previous, previous):
                return False
            fields = {
                "owner_id": owner, "conversation_id": conversation, "request_id": request,
                "execution_id": execution, "call_id": call, "action_digest": action,
                "tool_name": tool, "actor_hash": actor, "decision": decision,
                "reason_hash": reason_hash, "created_at": created,
                "previous_hash": stored_previous,
            }
            try:
                expected = cls._hash(fields)
            except (TypeError, ValueError, UnicodeEncodeError):
                return False
            if not isinstance(stored_hash, str) or not hmac.compare_digest(expected, stored_hash):
                return False
            previous = stored_hash
        return True

    def verify_chain(self) -> bool:
        with self._connect() as db:
            db.execute("BEGIN")
            try:
                valid = self._verify_chain_db(db)
                db.execute("COMMIT")
                return valid
            except Exception:
                db.execute("ROLLBACK")
                raise

    def append_resolution(self, *, owner_id: str, conversation_id: str, request_id: str,
                          execution_id: str, call_id: str, action_digest: str,
                          tool_name: str, actor_id: str, decision: str, reason: str,
                          expected_last_event_id: int) -> int:
        for name, value, limit in (
            ("owner_id", owner_id, 200), ("conversation_id", conversation_id, 64),
            ("request_id", request_id, 128), ("call_id", call_id, 64),
            ("tool_name", tool_name, 128), ("actor_id", actor_id, 200),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError("invalid_" + name)
        for name, value in (("execution_id", execution_id), ("action_digest", action_digest)):
            if not isinstance(value, str) or not _HEX64.fullmatch(value):
                raise ValueError("invalid_" + name)
        if decision not in _DECISIONS:
            raise ValueError("invalid_recovery_decision")
        if not isinstance(reason, str) or len(reason.strip()) < 12 or len(reason) > 2000:
            raise ValueError("recovery_reason_required")
        if type(expected_last_event_id) is not int or expected_last_event_id < 0:
            raise ValueError("expected_last_event_id_required")
        created = datetime.now(timezone.utc).isoformat()
        actor_hash, reason_hash = self._digest(actor_id), self._digest(reason.strip())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not self._verify_chain_db(db):
                    raise ConversationToolRecoveryAuditError("audit_integrity_check_failed")
                latest = db.execute("""SELECT event_id FROM conversation_tool_recovery_events
                    WHERE owner_id=? AND conversation_id=? AND execution_id=? AND call_id=?
                    ORDER BY event_id DESC LIMIT 1""",
                    (owner_id, conversation_id, execution_id, call_id)).fetchone()
                latest_id = latest[0] if latest else 0
                if latest_id != expected_last_event_id:
                    raise ConversationToolRecoveryAuditError("recovery_candidate_stale")
                previous_row = db.execute(
                    "SELECT event_hash FROM conversation_tool_recovery_events ORDER BY event_id DESC LIMIT 1"
                ).fetchone()
                previous_hash = previous_row[0] if previous_row else _ZERO_HASH
                fields = {
                    "owner_id": owner_id, "conversation_id": conversation_id,
                    "request_id": request_id, "execution_id": execution_id,
                    "call_id": call_id, "action_digest": action_digest,
                    "tool_name": tool_name, "actor_hash": actor_hash,
                    "decision": decision, "reason_hash": reason_hash,
                    "created_at": created, "previous_hash": previous_hash,
                }
                event_hash = self._hash(fields)
                cursor = db.execute("""INSERT INTO conversation_tool_recovery_events
                    (owner_id,conversation_id,request_id,execution_id,call_id,action_digest,
                     tool_name,actor_hash,decision,reason_hash,created_at,previous_hash,event_hash)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                    owner_id, conversation_id, request_id, execution_id, call_id,
                    action_digest, tool_name, actor_hash, decision, reason_hash,
                    created, previous_hash, event_hash,
                ))
                db.execute("COMMIT")
                return int(cursor.lastrowid)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def list_events(self, *, owner_id: str, conversation_id: str, limit: int = 100) -> list[dict]:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("invalid_owner_id")
        if not isinstance(conversation_id, str) or not conversation_id.strip() or len(conversation_id) > 64:
            raise ValueError("invalid_conversation_id")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._connect() as db:
            db.execute("BEGIN")
            try:
                # Verify and read under one SQLite snapshot so a concurrent
                # mutation cannot slip between integrity verification and listing.
                if not self._verify_chain_db(db):
                    raise ConversationToolRecoveryAuditError("audit_integrity_check_failed")
                rows = db.execute("""SELECT event_id,request_id,decision,created_at,actor_hash,
                    reason_hash,event_hash FROM conversation_tool_recovery_events
                    WHERE owner_id=? AND conversation_id=? ORDER BY event_id DESC LIMIT ?""",
                    (owner_id, conversation_id, limit)).fetchall()
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        keys = ("event_id","request_id","decision","created_at","actor_hash",
                "reason_hash","event_hash")
        return [dict(zip(keys, row)) for row in rows]

    def latest_event_id(self, *, owner_id: str, conversation_id: str,
                        execution_id: str, call_id: str) -> int:
        """Return the latest decision sequence for one exact owner-scoped call."""
        for name, value, limit in (
            ("owner_id", owner_id, 200), ("conversation_id", conversation_id, 64),
            ("call_id", call_id, 64),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError("invalid_" + name)
        if not isinstance(execution_id, str) or not _HEX64.fullmatch(execution_id):
            raise ValueError("invalid_execution_id")
        with self._connect() as db:
            row = db.execute("""SELECT event_id FROM conversation_tool_recovery_events
                WHERE owner_id=? AND conversation_id=? AND execution_id=? AND call_id=?
                ORDER BY event_id DESC LIMIT 1""",
                (owner_id, conversation_id, execution_id, call_id)).fetchone()
        return int(row[0]) if row else 0

    def latest_event(self, *, owner_id: str, conversation_id: str,
                     execution_id: str, call_id: str) -> dict | None:
        """Return a verified latest per-call decision with its complete binding."""
        for name, value, limit in (
            ("owner_id", owner_id, 200), ("conversation_id", conversation_id, 64),
            ("call_id", call_id, 64),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError("invalid_" + name)
        if not isinstance(execution_id, str) or not _HEX64.fullmatch(execution_id):
            raise ValueError("invalid_execution_id")
        with self._connect() as db:
            db.execute("BEGIN")
            try:
                if not self._verify_chain_db(db):
                    raise ConversationToolRecoveryAuditError("audit_integrity_check_failed")
                row = db.execute("""SELECT event_id,owner_id,conversation_id,request_id,
                    execution_id,call_id,action_digest,tool_name,decision,created_at,event_hash
                    FROM conversation_tool_recovery_events
                    WHERE owner_id=? AND conversation_id=? AND execution_id=? AND call_id=?
                    ORDER BY event_id DESC LIMIT 1""",
                    (owner_id, conversation_id, execution_id, call_id)).fetchone()
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        if row is None:
            return None
        return {"event_id": row[0], "owner_id": row[1],
                "conversation_id": row[2], "request_id": row[3],
                "execution_id": row[4], "call_id": row[5],
                "action_digest": row[6], "tool_name": row[7],
                "decision": row[8], "created_at": row[9], "event_hash": row[10]}
