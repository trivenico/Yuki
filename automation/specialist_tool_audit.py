"""Bounded append-only hash-chained audit ledger for specialist tool calls.

Capacity exhaustion or persistence failure is a hard failure: callers must not
continue privileged operations without durable audit evidence. SQLite is
single-host/local-filesystem storage, not a distributed audit service.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import uuid
from typing import Any

from core.agent_results import validate_agent_result
from core.sqlite_file_security import prepare_private_sqlite_path

_HASH = re.compile(r"^[a-f0-9]{64}$")
_EVENTS = frozenset({
    "invocation_started", "invocation_completed", "invocation_failed",
    "invocation_denied", "tool_authorization", "tool_execution",
})
_OUTCOMES = frozenset({"started", "completed", "failed", "denied", "allowed"})
_MAX_PAYLOAD_BYTES = 8_000
_DEFAULT_MAX_ENTRIES = 100_000


def build_authorized_read_tool_audit_callback(audit_store, *, agent_id: str):
    """Adapt workspace-tool audit events into the durable specialist ledger.

    The callback is deliberately fail-closed: a ledger write failure propagates
    to AuthorizedReadOnlyTools, which refuses to execute the read handler.
    """
    if not isinstance(audit_store, SpecialistToolAuditStore):
        raise TypeError("audit_store must be a SpecialistToolAuditStore")
    if not isinstance(agent_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id
    ):
        raise ValueError("specialist_tool_audit_agent_id_invalid")

    outcomes = {
        "started": "started",
        "succeeded": "completed",
        "failed": "failed",
        "rejected": "denied",
    }

    def record(event: dict) -> None:
        if type(event) is not dict:
            raise ValueError("specialist_tool_audit_event_invalid")
        correlation_id = event.get("correlation_id")
        outcome = outcomes.get(event.get("outcome"))
        actor_id = event.get("actor_id")
        tool_name = event.get("tool")
        code = event.get("code")
        if (not isinstance(actor_id, str) or not actor_id
                or not isinstance(tool_name, str) or not tool_name
                or not isinstance(code, str) or not code or outcome is None):
            raise ValueError("specialist_tool_audit_event_invalid")
        audit_store.append(
            correlation_id=correlation_id,
            event_type="tool_execution",
            outcome=outcome,
            payload={
                "agent_id": agent_id, "actor_id": actor_id[:200],
                "tool": tool_name[:100], "code": code[:100],
            },
        )

    return record


class SpecialistToolAuditCapacityError(RuntimeError):
    """The audit ledger reached fixed capacity; new operations fail closed."""


class SpecialistToolAuditStore:
    """Persist bounded correlated events in a transactional SHA-256 chain."""

    def __init__(self, database_path: str, *, max_entries: int = _DEFAULT_MAX_ENTRIES):
        if type(max_entries) is not int or not 1 <= max_entries <= 1_000_000:
            raise ValueError("specialist_tool_audit_capacity_invalid")
        self.max_entries = max_entries
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS specialist_tool_audit (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    correlation_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL UNIQUE
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_specialist_tool_audit_correlation "
                "ON specialist_tool_audit(correlation_id, sequence)"
            )

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def _db(self):
        db = self._connect()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _canonical(value: Any) -> str:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        )

    @classmethod
    def _entry_hash(
        cls, *, sequence: int, event_id: str, correlation_id: str,
        event_type: str, outcome: str, occurred_at: str,
        payload_json: str, previous_hash: str,
    ) -> str:
        material = cls._canonical({
            "sequence": sequence, "event_id": event_id,
            "correlation_id": correlation_id, "event_type": event_type,
            "outcome": outcome, "occurred_at": occurred_at,
            "payload_json": payload_json, "previous_hash": previous_hash,
        })
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def append(
        self, *, correlation_id: str, event_type: str, outcome: str,
        payload: dict, occurred_at: str | None = None,
    ) -> dict:
        try:
            parsed_id = uuid.UUID(correlation_id)
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("specialist_tool_audit_correlation_id_invalid") from exc
        if (str(parsed_id) != correlation_id
                or not isinstance(event_type, str) or event_type not in _EVENTS
                or not isinstance(outcome, str) or outcome not in _OUTCOMES):
            raise ValueError("specialist_tool_audit_event_invalid")
        if type(payload) is not dict:
            raise ValueError("specialist_tool_audit_payload_invalid")
        detached = validate_agent_result(
            payload, max_bytes=_MAX_PAYLOAD_BYTES, max_depth=5, max_nodes=100,
        )
        payload_json = self._canonical(detached)
        if len(payload_json.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
            raise ValueError("specialist_tool_audit_payload_too_large")
        timestamp = occurred_at or datetime.now(timezone.utc).isoformat()
        if not isinstance(timestamp, str) or not timestamp or len(timestamp) > 64 or "\x00" in timestamp:
            raise ValueError("specialist_tool_audit_timestamp_invalid")
        try:
            parsed_timestamp = datetime.fromisoformat(timestamp)
        except ValueError as exc:
            raise ValueError("specialist_tool_audit_timestamp_invalid") from exc
        if parsed_timestamp.tzinfo is None:
            raise ValueError("specialist_tool_audit_timestamp_must_be_aware")
        event_id = str(uuid.uuid4())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute(
                "SELECT sequence, entry_hash FROM specialist_tool_audit "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 1 if last is None else last["sequence"] + 1
            if sequence > self.max_entries:
                raise SpecialistToolAuditCapacityError(
                    "specialist_tool_audit_capacity_reached"
                )
            previous_hash = "0" * 64 if last is None else last["entry_hash"]
            entry_hash = self._entry_hash(
                sequence=sequence, event_id=event_id,
                correlation_id=correlation_id, event_type=event_type,
                outcome=outcome, occurred_at=timestamp,
                payload_json=payload_json, previous_hash=previous_hash,
            )
            db.execute("""
                INSERT INTO specialist_tool_audit(
                    sequence,event_id,correlation_id,event_type,outcome,occurred_at,
                    payload_json,previous_hash,entry_hash
                ) VALUES(?,?,?,?,?,?,?,?,?)
            """, (
                sequence, event_id, correlation_id, event_type, outcome,
                timestamp, payload_json, previous_hash, entry_hash,
            ))
        return {
            "sequence": sequence, "event_id": event_id,
            "correlation_id": correlation_id, "event_type": event_type,
            "outcome": outcome, "occurred_at": timestamp,
            "previous_hash": previous_hash, "entry_hash": entry_hash,
        }

    def list_events(
        self, *, after_sequence: int = 0, limit: int = 100,
        agent_id: str | None = None, correlation_id: str | None = None,
    ) -> tuple[dict, ...]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence_invalid")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        clauses, params = ["sequence > ?"], [after_sequence]
        if agent_id is not None:
            if not isinstance(agent_id, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id
            ):
                raise ValueError("agent_id_invalid")
            clauses.append("json_extract(payload_json, '$.agent_id') = ?")
            params.append(agent_id)
        if correlation_id is not None:
            try:
                parsed = uuid.UUID(correlation_id)
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError("correlation_id_invalid") from exc
            if str(parsed) != correlation_id:
                raise ValueError("correlation_id_invalid")
            clauses.append("correlation_id = ?")
            params.append(correlation_id)
        params.append(limit)
        with self._db() as db:
            rows = db.execute(
                "SELECT sequence,event_id,correlation_id,event_type,outcome,occurred_at,"
                "payload_json,previous_hash,entry_hash FROM specialist_tool_audit WHERE "
                + " AND ".join(clauses) + " ORDER BY sequence ASC LIMIT ?",
                params,
            ).fetchall()
        return tuple({
            "sequence": row["sequence"], "event_id": row["event_id"],
            "correlation_id": row["correlation_id"], "event_type": row["event_type"],
            "outcome": row["outcome"], "occurred_at": row["occurred_at"],
            "payload": json.loads(row["payload_json"]),
            "previous_hash": row["previous_hash"], "entry_hash": row["entry_hash"],
        } for row in rows)

    def get_status(self) -> dict:
        with self._db() as db:
            row = db.execute(
                "SELECT COUNT(*) AS entries, MAX(sequence) AS last_sequence "
                "FROM specialist_tool_audit"
            ).fetchone()
        entries = row["entries"]
        return {
            "entries": entries, "capacity": self.max_entries,
            "remaining": max(0, self.max_entries - entries),
            "capacity_reached": entries >= self.max_entries,
            "last_sequence": row["last_sequence"] or 0,
        }

    def verify_integrity(self) -> dict:
        with self._db() as db:
            rows = db.execute(
                "SELECT sequence,event_id,correlation_id,event_type,outcome,occurred_at,"
                "payload_json,previous_hash,entry_hash FROM specialist_tool_audit "
                "ORDER BY sequence ASC"
            ).fetchall()
        previous = "0" * 64
        for expected, row in enumerate(rows, start=1):
            if row["sequence"] != expected or row["previous_hash"] != previous:
                return {
                    "valid": False, "verified_entries": expected - 1,
                    "failed_sequence": row["sequence"], "reason": "chain_link_invalid",
                }
            try:
                payload = json.loads(row["payload_json"])
                if self._canonical(payload) != row["payload_json"]:
                    raise ValueError("payload_not_canonical")
                digest = self._entry_hash(
                    sequence=row["sequence"], event_id=row["event_id"],
                    correlation_id=row["correlation_id"], event_type=row["event_type"],
                    outcome=row["outcome"], occurred_at=row["occurred_at"],
                    payload_json=row["payload_json"], previous_hash=row["previous_hash"],
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                return {
                    "valid": False, "verified_entries": expected - 1,
                    "failed_sequence": row["sequence"], "reason": "entry_invalid",
                }
            if not _HASH.fullmatch(row["entry_hash"]) or row["entry_hash"] != digest:
                return {
                    "valid": False, "verified_entries": expected - 1,
                    "failed_sequence": row["sequence"], "reason": "entry_hash_invalid",
                }
            previous = row["entry_hash"]
        return {
            "valid": True, "verified_entries": len(rows),
            "last_sequence": len(rows), "last_hash": previous,
        }