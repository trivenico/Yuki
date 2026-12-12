"""Durable state ledger for approved structured tool executions.

The ledger coordinates local execution state; it cannot make an external side
effect transactional. Unknown executions are never automatically reclaimed.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import sqlite3
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path

_EXECUTION_ID = re.compile(r"^[a-f0-9]{64}$")
_CALL_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TOOL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")


class ExecutionLedgerConflict(RuntimeError):
    """Raised when an execution identity is reused with different content."""


class SQLiteToolExecutionLedger:
    """Transactional per-call execution ledger with fail-closed recovery semantics."""

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path.")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tool_execution_ledger (
                execution_id TEXT NOT NULL,
                call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN
                    ('prepared','claimed','started','completed','unknown')),
                idempotency_supported INTEGER NOT NULL CHECK(idempotency_supported IN (0,1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                result_output TEXT,
                result_sha256 TEXT,
                result_status TEXT,
                result_version INTEGER,
                PRIMARY KEY (execution_id, call_id)
            )""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(tool_execution_ledger)")}
            for name, declaration in (("result_output", "TEXT"), ("result_sha256", "TEXT"), ("result_status", "TEXT"), ("result_version", "INTEGER")):
                if name not in columns:
                    db.execute(f"ALTER TABLE tool_execution_ledger ADD COLUMN {name} {declaration}")
            db.execute("""CREATE TABLE IF NOT EXISTS tool_execution_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                execution_id TEXT NOT NULL,
                call_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                result_sha256 TEXT,
                created_at TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_tool_execution_events_execution
                ON tool_execution_events(execution_id, event_id)""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_tool_execution_events_call
                ON tool_execution_events(execution_id, call_id, event_id)""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_tool_execution_state
                ON tool_execution_ledger(state, updated_at)""")
            db.execute("""CREATE TABLE IF NOT EXISTS tool_execution_recovery_fences (
                execution_id TEXT NOT NULL,
                call_id TEXT NOT NULL,
                decision TEXT NOT NULL CHECK(decision='not_executed'),
                created_at TEXT NOT NULL,
                audit_pending INTEGER NOT NULL DEFAULT 1 CHECK(audit_pending IN (0,1)),
                audit_event_id INTEGER,
                PRIMARY KEY (execution_id, call_id),
                FOREIGN KEY (execution_id, call_id)
                    REFERENCES tool_execution_ledger(execution_id, call_id)
            )""")
            fence_columns = {row[1] for row in db.execute("PRAGMA table_info(tool_execution_recovery_fences)")}
            if "audit_pending" not in fence_columns:
                db.execute("ALTER TABLE tool_execution_recovery_fences ADD COLUMN audit_pending INTEGER NOT NULL DEFAULT 1")
            if "audit_event_id" not in fence_columns:
                db.execute("ALTER TABLE tool_execution_recovery_fences ADD COLUMN audit_event_id INTEGER")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _validate_identity(execution_id: str, call_id: str) -> None:
        if not isinstance(execution_id, str) or not _EXECUTION_ID.fullmatch(execution_id):
            raise ValueError("execution_id must be a lowercase SHA-256 identifier.")
        if not isinstance(call_id, str) or not _CALL_ID.fullmatch(call_id):
            raise ValueError("call_id must be a bounded identifier.")

    @classmethod
    def _validate(cls, execution_id: str, call_id: str, tool_name: str) -> None:
        cls._validate_identity(execution_id, call_id)
        if not isinstance(tool_name, str) or not _TOOL_NAME.fullmatch(tool_name):
            raise ValueError("tool_name must be a valid registered tool name.")

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _payload_hash(arguments: Any) -> str:
        try:
            encoded = json.dumps(arguments, sort_keys=True, ensure_ascii=False,
                                 separators=(",", ":"), allow_nan=False)
            return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise ValueError("arguments must be finite JSON-compatible data.") from exc

    @staticmethod
    def _record(row) -> dict[str, Any]:
        keys = ("execution_id", "call_id", "tool_name", "payload_hash", "state",
                "idempotency_supported", "created_at", "updated_at")
        record = dict(zip(keys, row))
        record["idempotency_supported"] = bool(record["idempotency_supported"])
        return record

    @staticmethod
    def _event_digest(event: dict[str, Any]) -> str:
        canonical = json.dumps(event, sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(("yuki-tool-execution-event:v1:" + canonical).encode("utf-8")).hexdigest()

    @classmethod
    def _append_event(cls, db, *, execution_id: str, call_id: str, event_type: str,
                      tool_name: str, payload_hash: str, created_at: str,
                      result_sha256: str | None = None) -> int:
        previous = db.execute(
            "SELECT event_hash FROM tool_execution_events WHERE execution_id=? ORDER BY event_id DESC LIMIT 1",
            (execution_id,),
        ).fetchone()
        previous_hash = previous[0] if previous else "0" * 64
        event = {
            "execution_id": execution_id, "call_id": call_id, "event_type": event_type,
            "tool_name": tool_name, "payload_hash": payload_hash,
            "result_sha256": result_sha256, "created_at": created_at,
            "previous_hash": previous_hash,
        }
        event_hash = cls._event_digest(event)
        cursor = db.execute("""INSERT INTO tool_execution_events
            (execution_id,call_id,event_type,tool_name,payload_hash,result_sha256,
             created_at,previous_hash,event_hash) VALUES (?,?,?,?,?,?,?,?,?)""",
            (execution_id, call_id, event_type, tool_name, payload_hash, result_sha256,
             created_at, previous_hash, event_hash))
        return int(cursor.lastrowid)

    def verify_event_chain(self, execution_id: str | None = None,
                           call_id: str | None = None) -> bool:
        """Verify hash links and completeness against every durable call record."""
        if execution_id is not None and (
            not isinstance(execution_id, str) or not _EXECUTION_ID.fullmatch(execution_id)
        ):
            raise ValueError("execution_id must be a lowercase SHA-256 identifier.")
        if call_id is not None and (
            not isinstance(call_id, str) or not _CALL_ID.fullmatch(call_id)
        ):
            raise ValueError("call_id must be a bounded identifier.")
        with self._connect() as db:
            # Both tables must be read from one SQLite snapshot while writers may
            # continue to append lifecycle transitions on other connections.
            db.execute("BEGIN")
            event_query = """SELECT event_id,execution_id,call_id,event_type,tool_name,
                payload_hash,result_sha256,created_at,previous_hash,event_hash
                FROM tool_execution_events"""
            record_query = """SELECT execution_id,call_id,tool_name,payload_hash,state,
                result_output,result_sha256,result_status,result_version
                FROM tool_execution_ledger"""
            fence_query = """SELECT execution_id,call_id,decision,created_at,
                audit_pending,audit_event_id FROM tool_execution_recovery_fences"""
            if execution_id is None:
                event_rows = db.execute(event_query + " ORDER BY event_id").fetchall()
                record_rows = db.execute(record_query + " ORDER BY execution_id,call_id").fetchall()
                fence_rows = db.execute(fence_query + " ORDER BY execution_id,call_id").fetchall()
            else:
                event_rows = db.execute(
                    event_query + " WHERE execution_id=? ORDER BY event_id", (execution_id,)
                ).fetchall()
                record_rows = db.execute(
                    record_query + " WHERE execution_id=? ORDER BY call_id", (execution_id,)
                ).fetchall()
                fence_rows = db.execute(
                    fence_query + " WHERE execution_id=? ORDER BY call_id", (execution_id,)
                ).fetchall()
            db.execute("COMMIT")

        previous_by_execution: dict[str, str] = {}
        events_by_call: dict[tuple[str, str], list[dict[str, Any]]] = {}
        fences_by_call = {(row[0], row[1]): row[2:] for row in fence_rows}
        for row in event_rows:
            previous_hash = previous_by_execution.get(row[1], "0" * 64)
            event = {
                "execution_id": row[1], "call_id": row[2], "event_type": row[3],
                "tool_name": row[4], "payload_hash": row[5], "result_sha256": row[6],
                "created_at": row[7], "previous_hash": previous_hash,
            }
            if row[8] != previous_hash or not hmac.compare_digest(
                self._event_digest(event), row[9]
            ):
                return False
            previous_by_execution[row[1]] = row[9]
            events_by_call.setdefault((row[1], row[2]), []).append({
                "event_id": row[0], "event_type": row[3], "tool_name": row[4],
                "payload_hash": row[5], "result_sha256": row[6],
                "created_at": row[7],
            })

        valid_prefixes = {
            ("prepared",),
            ("prepared", "claimed"),
            ("prepared", "claimed", "started"),
            ("prepared", "claimed", "started", "completed"),
            ("prepared", "claimed", "started", "unknown"),
            ("prepared", "fenced_not_executed"),
            ("prepared", "claimed", "fenced_not_executed"),
            ("prepared", "fenced_not_executed", "recovery_audited"),
            ("prepared", "claimed", "fenced_not_executed", "recovery_audited"),
        }
        seen_calls: set[tuple[str, str]] = set()
        for row in record_rows:
            key = (row[0], row[1])
            seen_calls.add(key)
            events = events_by_call.get(key, [])
            if not events or any(
                (event["tool_name"], event["payload_hash"]) != (row[2], row[3])
                for event in events
            ):
                return False
            kinds = tuple(event["event_type"] for event in events)
            if kinds not in valid_prefixes:
                return False
            fence = fences_by_call.get(key)
            fence_events = [event for event in events
                            if event["event_type"] == "fenced_not_executed"]
            audit_events = [event for event in events
                            if event["event_type"] == "recovery_audited"]
            if fence is None:
                if fence_events or audit_events:
                    return False
            else:
                decision, fence_created_at, audit_pending, audit_event_id = fence
                if (decision != "not_executed" or len(fence_events) != 1
                        or fence_events[0]["created_at"] != fence_created_at
                        or type(audit_pending) is not int or audit_pending not in (0, 1)):
                    return False
                if audit_pending:
                    if audit_event_id is not None or audit_events:
                        return False
                elif (type(audit_event_id) is not int or audit_event_id < 1
                      or len(audit_events) != 1):
                    return False
            terminal = "fenced_not_executed" if kinds[-1] == "recovery_audited" else kinds[-1]
            if row[4] != terminal and not (
                terminal == "fenced_not_executed" and row[4] in {"prepared", "claimed"}
            ):
                return False
            if row[4] == "completed":
                output, digest, status, version = row[5], row[6], row[7], row[8]
                completed_events = [event for event in events if event["event_type"] == "completed"]
                if (not isinstance(output, str) or not isinstance(digest, str)
                        or status not in {"completed", "completed_output_truncated"}
                        or version != 1 or not completed_events):
                    return False
                try:
                    actual_digest = hashlib.sha256(output.encode("utf-8", errors="strict")).hexdigest()
                except UnicodeEncodeError:
                    return False
                if (not hmac.compare_digest(actual_digest, digest)
                        or completed_events[-1]["result_sha256"] != digest):
                    return False

        return (seen_calls == set(events_by_call)
                and set(fences_by_call) <= seen_calls
                and (call_id is None or (execution_id, call_id) in seen_calls))

    def verify_call_history(self, execution_id: str, call_id: str) -> bool:
        """Verify one call using the same SQLite snapshot as its durable state."""
        self._validate_identity(execution_id, call_id)
        return self.verify_event_chain(execution_id, call_id)

    def list_events(self, execution_id: str, call_id: str) -> list[dict[str, Any]]:
        self._validate_identity(execution_id, call_id)
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,event_type,tool_name,payload_hash,
                result_sha256,created_at,previous_hash,event_hash
                FROM tool_execution_events WHERE execution_id=? AND call_id=?
                ORDER BY event_id""", (execution_id, call_id)).fetchall()
        keys = ("event_id", "event_type", "tool_name", "payload_hash",
                "result_sha256", "created_at", "previous_hash", "event_hash")
        return [dict(zip(keys, row)) for row in rows]

    def prepare(self, execution_id: str, call_id: str, tool_name: str,
                arguments: Any, *, idempotency_supported: bool = False) -> dict[str, Any]:
        self._validate(execution_id, call_id, tool_name)
        if type(idempotency_supported) is not bool:
            raise ValueError("idempotency_supported must be a boolean.")
        digest, now = self._payload_hash(arguments), self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("""INSERT OR IGNORE INTO tool_execution_ledger
                    (execution_id,call_id,tool_name,payload_hash,state,
                     idempotency_supported,created_at,updated_at)
                    VALUES (?,?,?,?, 'prepared',?,?,?)""",
                    (execution_id, call_id, tool_name, digest,
                     int(idempotency_supported), now, now))
                row = db.execute("""SELECT execution_id,call_id,tool_name,payload_hash,state,
                    idempotency_supported,created_at,updated_at
                    FROM tool_execution_ledger WHERE execution_id=? AND call_id=?""",
                    (execution_id, call_id)).fetchone()
                if db.execute("SELECT changes()").fetchone()[0] == 1:
                    self._append_event(db, execution_id=execution_id, call_id=call_id,
                                       event_type="prepared", tool_name=tool_name,
                                       payload_hash=digest, created_at=now)
                if row[2] != tool_name or row[3] != digest or bool(row[5]) != idempotency_supported:
                    raise ExecutionLedgerConflict("execution identity already exists with different content.")
                db.execute("COMMIT")
                return self._record(row)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def _transition(self, execution_id: str, call_id: str, expected: str,
                    target: str) -> dict[str, Any] | None:
        self._validate_identity(execution_id, call_id)
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                fenced = db.execute("""SELECT 1 FROM tool_execution_recovery_fences
                    WHERE execution_id=? AND call_id=?""", (execution_id, call_id)).fetchone()
                if target in {"claimed", "started"} and fenced is not None:
                    db.execute("COMMIT")
                    return None
                changed = db.execute("""UPDATE tool_execution_ledger SET state=?,updated_at=?
                    WHERE execution_id=? AND call_id=? AND state=?""",
                    (target, now, execution_id, call_id, expected)).rowcount
                row = db.execute("""SELECT execution_id,call_id,tool_name,payload_hash,state,
                    idempotency_supported,created_at,updated_at FROM tool_execution_ledger
                    WHERE execution_id=? AND call_id=?""", (execution_id, call_id)).fetchone()
                if changed:
                    self._append_event(db, execution_id=execution_id, call_id=call_id,
                                       event_type=target, tool_name=row[2],
                                       payload_hash=row[3], created_at=now)
                db.execute("COMMIT")
                if not changed:
                    return None
                return self._record(row)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def claim(self, execution_id: str, call_id: str) -> dict[str, Any] | None:
        """Atomically claim a prepared record; claimed/started/unknown never replay."""
        return self._transition(execution_id, call_id, "prepared", "claimed")

    def mark_started(self, execution_id: str, call_id: str) -> dict[str, Any] | None:
        return self._transition(execution_id, call_id, "claimed", "started")

    def complete(self, execution_id: str, call_id: str, output: str,
                result_status: str = "completed") -> dict[str, Any] | None:
        """Atomically persist bounded output and transition started -> completed."""
        self._validate_identity(execution_id, call_id)
        if not isinstance(output, str) or result_status not in {"completed", "completed_output_truncated"}:
            raise ValueError("completed tool result is invalid.")
        try:
            encoded = output.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("tool result must be valid UTF-8.") from exc
        if len(encoded) > 3_600:
            raise ValueError("tool result exceeds the durable result limit.")
        digest, now = hashlib.sha256(encoded).hexdigest(), self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                changed = db.execute("""UPDATE tool_execution_ledger
                    SET state='completed',updated_at=?,result_output=?,result_sha256=?,
                        result_status=?,result_version=1
                    WHERE execution_id=? AND call_id=? AND state='started'""",
                    (now, output, digest, result_status, execution_id, call_id)).rowcount
                row = db.execute("""SELECT execution_id,call_id,tool_name,payload_hash,state,
                    idempotency_supported,created_at,updated_at FROM tool_execution_ledger
                    WHERE execution_id=? AND call_id=?""", (execution_id, call_id)).fetchone()
                if changed:
                    self._append_event(db, execution_id=execution_id, call_id=call_id,
                                       event_type="completed", tool_name=row[2],
                                       payload_hash=row[3], created_at=now,
                                       result_sha256=digest)
                db.execute("COMMIT")
                return self._record(row) if changed else None
            except Exception:
                db.execute("ROLLBACK")
                raise

    def get_result(self, execution_id: str, call_id: str) -> dict[str, Any] | None:
        """Read a completed result only after validating its checksum and bounds."""
        self._validate_identity(execution_id, call_id)
        with self._connect() as db:
            row = db.execute("""SELECT execution_id,call_id,tool_name,payload_hash,state,
                result_output,result_sha256,result_status,result_version
                FROM tool_execution_ledger WHERE execution_id=? AND call_id=?""",
                (execution_id, call_id)).fetchone()
        if row is None:
            return None
        if (row[4] != "completed" or row[5] is None or row[6] is None
                or row[7] not in {"completed", "completed_output_truncated"} or row[8] != 1):
            raise ExecutionLedgerConflict("completed_tool_result_missing_or_invalid")
        try:
            encoded = row[5].encode("utf-8", errors="strict")
        except (AttributeError, UnicodeEncodeError) as exc:
            raise ExecutionLedgerConflict("completed_tool_result_invalid") from exc
        if len(encoded) > 3_600 or hashlib.sha256(encoded).hexdigest() != row[6]:
            raise ExecutionLedgerConflict("completed_tool_result_integrity_failed")
        return {"execution_id": row[0], "call_id": row[1], "tool_name": row[2],
                "payload_hash": row[3], "state": row[4], "output": row[5],
                "result_sha256": row[6], "result_status": row[7], "result_version": row[8]}

    def mark_unknown(self, execution_id: str, call_id: str) -> dict[str, Any] | None:
        return self._transition(execution_id, call_id, "started", "unknown")

    def fence_not_executed(self, execution_id: str, call_id: str) -> dict[str, Any]:
        """Durably prevent a prepared/claimed call from advancing to execution.

        The fence and lifecycle transitions share this database transaction
        boundary, so whichever operation commits first determines the outcome.
        """
        self._validate_identity(execution_id, call_id)
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("""SELECT execution_id,call_id,tool_name,payload_hash,state,
                    idempotency_supported,created_at,updated_at FROM tool_execution_ledger
                    WHERE execution_id=? AND call_id=?""", (execution_id, call_id)).fetchone()
                if row is None or row[4] not in {"prepared", "claimed"}:
                    raise ExecutionLedgerConflict("ledger_cannot_prove_non_execution")
                inserted = db.execute("""INSERT OR IGNORE INTO tool_execution_recovery_fences
                    (execution_id,call_id,decision,created_at) VALUES (?,?,?,?)""",
                    (execution_id, call_id, "not_executed", now)).rowcount
                if inserted:
                    self._append_event(db, execution_id=execution_id, call_id=call_id,
                                       event_type="fenced_not_executed", tool_name=row[2],
                                       payload_hash=row[3], created_at=now)
                db.execute("COMMIT")
                return self._record(row)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def get_recovery_fence(self, execution_id: str, call_id: str) -> dict[str, Any] | None:
        """Return durable fence and audit-receipt state without changing execution."""
        self._validate_identity(execution_id, call_id)
        with self._connect() as db:
            row = db.execute("""SELECT decision,created_at,audit_pending,audit_event_id
                FROM tool_execution_recovery_fences WHERE execution_id=? AND call_id=?""",
                (execution_id, call_id)).fetchone()
        if row is None:
            return None
        return {"decision": row[0], "created_at": row[1],
                "audit_pending": bool(row[2]), "audit_event_id": row[3]}

    def mark_recovery_audited(self, execution_id: str, call_id: str,
                              audit_event_id: int) -> dict[str, Any]:
        """Record the audit receipt after its independent journal commit."""
        self._validate_identity(execution_id, call_id)
        if type(audit_event_id) is not int or audit_event_id < 1:
            raise ValueError("audit_event_id must be a positive integer")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("""SELECT audit_pending,audit_event_id
                    FROM tool_execution_recovery_fences WHERE execution_id=? AND call_id=?""",
                    (execution_id, call_id)).fetchone()
                if row is None:
                    raise ExecutionLedgerConflict("recovery_fence_not_found")
                if row[1] is not None and row[1] != audit_event_id:
                    raise ExecutionLedgerConflict("recovery_audit_receipt_conflict")
                db.execute("""UPDATE tool_execution_recovery_fences
                    SET audit_pending=0,audit_event_id=?
                    WHERE execution_id=? AND call_id=?""",
                    (audit_event_id, execution_id, call_id))
                ledger_row = db.execute("""SELECT tool_name,payload_hash FROM tool_execution_ledger
                    WHERE execution_id=? AND call_id=?""", (execution_id, call_id)).fetchone()
                if ledger_row is None:
                    raise ExecutionLedgerConflict("recovery_ledger_record_not_found")
                if row[0]:
                    self._append_event(db, execution_id=execution_id, call_id=call_id,
                                       event_type="recovery_audited", tool_name=ledger_row[0],
                                       payload_hash=ledger_row[1], created_at=self._now())
                db.execute("COMMIT")
                return {"audit_pending": False, "audit_event_id": audit_event_id}
            except Exception:
                db.execute("ROLLBACK")
                raise

    def get(self, execution_id: str, call_id: str) -> dict[str, Any] | None:
        self._validate_identity(execution_id, call_id)
        with self._connect() as db:
            row = db.execute("""SELECT execution_id,call_id,tool_name,payload_hash,state,
                idempotency_supported,created_at,updated_at FROM tool_execution_ledger
                WHERE execution_id=? AND call_id=?""", (execution_id, call_id)).fetchone()
        return self._record(row) if row else None

    def list_for_execution(self, execution_id: str) -> list[dict[str, Any]]:
        """Return metadata for every call in one opaque execution, including completed calls."""
        if not isinstance(execution_id, str) or not _EXECUTION_ID.fullmatch(execution_id):
            raise ValueError("execution_id must be a lowercase SHA-256 identifier.")
        with self._connect() as db:
            rows = db.execute("""SELECT execution_id,call_id,tool_name,payload_hash,state,
                idempotency_supported,created_at,updated_at FROM tool_execution_ledger
                WHERE execution_id=? ORDER BY created_at,call_id""", (execution_id,)).fetchall()
        return [self._record(row) for row in rows]

    def list_recoverable(self, *, limit: int = 100) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000.")
        with self._connect() as db:
            rows = db.execute("""SELECT execution_id,call_id,tool_name,payload_hash,state,
                idempotency_supported,created_at,updated_at FROM tool_execution_ledger
                WHERE state IN ('claimed','started','unknown')
                ORDER BY created_at,execution_id,call_id LIMIT ?""", (limit,)).fetchall()
        return [self._record(row) for row in rows]
