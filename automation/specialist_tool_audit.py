"""Bounded, append-only, hash-chained audit ledger for specialist tool calls.

The ledger refuses new writes at its configured capacity rather than pruning
history and silently breaking the verification chain. SQLite is single-host.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import math
import hashlib
import json
import re
import sqlite3
import uuid
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path

_HASH = re.compile(r"^[a-f0-9]{64}$")
_EVENTS = frozenset({"invocation_started", "invocation_completed", "invocation_failed",
                     "invocation_denied", "tool_authorization", "tool_execution"})
_OUTCOMES = frozenset({"started", "completed", "failed", "denied", "allowed"})
_MAX_PAYLOAD_BYTES = 8_000
_DEFAULT_MAX_ENTRIES = 100_000


class SpecialistToolAuditCapacityError(RuntimeError):
    """The audit ledger reached its fixed capacity; operations fail closed."""


class SpecialistToolAuditStore:
    """Persist bounded specialist-tool events in a transactional SHA-256 chain."""

    def __init__(self, database_path: str, *, max_entries: int = _DEFAULT_MAX_ENTRIES):
        if type(max_entries) is not int or not 1 <= max_entries <= 1_000_000:
            raise ValueError("specialist_tool_audit_capacity_invalid")
        self.max_entries = max_entries
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db, db:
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

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _canonical(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)

    @staticmethod
    def _validate_payload(value: Any, *, depth: int = 0, active: set[int] | None = None,
                          budget: list[int] | None = None) -> None:
        active = set() if active is None else active
        budget = [512] if budget is None else budget
        budget[0] -= 1
        if budget[0] < 0 or depth > 8:
            raise ValueError("specialist_tool_audit_payload_too_complex")
        if value is None or type(value) in (bool, int, str):
            return
        if type(value) is float:
            if not math.isfinite(value):
                raise ValueError("specialist_tool_audit_payload_invalid")
            return
        if type(value) not in (dict, list):
            raise ValueError("specialist_tool_audit_payload_invalid")
        identity = id(value)
        if identity in active:
            raise ValueError("specialist_tool_audit_payload_invalid")
        active.add(identity)
        try:
            if type(value) is dict:
                for key, item in value.items():
                    if not isinstance(key, str):
                        raise ValueError("specialist_tool_audit_payload_invalid")
                    SpecialistToolAuditStore._validate_payload(
                        item, depth=depth + 1, active=active, budget=budget,
                    )
            else:
                for item in value:
                    SpecialistToolAuditStore._validate_payload(
                        item, depth=depth + 1, active=active, budget=budget,
                    )
        finally:
            active.remove(identity)

    @classmethod
    def _entry_hash(cls, *, sequence: int, event_id: str, correlation_id: str,
                    event_type: str, outcome: str, occurred_at: str,
                    payload_json: str, previous_hash: str) -> str:
        material = cls._canonical({
            "sequence": sequence, "event_id": event_id,
            "correlation_id": correlation_id, "event_type": event_type,
            "outcome": outcome, "occurred_at": occurred_at,
            "payload_json": payload_json, "previous_hash": previous_hash,
        })
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def append(self, *, correlation_id: str, event_type: str, outcome: str,
               payload: dict, occurred_at: str | None = None) -> dict:
        try:
            parsed_id = uuid.UUID(correlation_id)
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("specialist_tool_audit_correlation_id_invalid") from exc
        if (str(parsed_id) != correlation_id or not isinstance(event_type, str)
                or event_type not in _EVENTS or not isinstance(outcome, str)
                or outcome not in _OUTCOMES):
            raise ValueError("specialist_tool_audit_event_invalid")
        if not isinstance(payload, dict):
            raise ValueError("specialist_tool_audit_payload_invalid")
        self._validate_payload(payload)
        try:
            payload_json = self._canonical(payload)
            if len(payload_json.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
                raise ValueError("specialist_tool_audit_payload_too_large")
        except (TypeError, RecursionError, UnicodeError) as exc:
            raise ValueError("specialist_tool_audit_payload_invalid") from exc
        timestamp = occurred_at or datetime.now(timezone.utc).isoformat()
        if not isinstance(timestamp, str) or not timestamp or len(timestamp) > 64:
            raise ValueError("specialist_tool_audit_timestamp_invalid")
        try:
            parsed_timestamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("specialist_tool_audit_timestamp_invalid") from exc
        if parsed_timestamp.tzinfo is None:
            raise ValueError("specialist_tool_audit_timestamp_invalid")
        timestamp = parsed_timestamp.astimezone(timezone.utc).isoformat()
        event_id = str(uuid.uuid4())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute(
                "SELECT sequence, entry_hash FROM specialist_tool_audit ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 1 if last is None else last["sequence"] + 1
            if sequence > self.max_entries:
                raise SpecialistToolAuditCapacityError("specialist_tool_audit_capacity_reached")
            previous_hash = "0" * 64 if last is None else last["entry_hash"]
            entry_hash = self._entry_hash(
                sequence=sequence, event_id=event_id, correlation_id=correlation_id,
                event_type=event_type, outcome=outcome, occurred_at=timestamp,
                payload_json=payload_json, previous_hash=previous_hash,
            )
            db.execute("""
                INSERT INTO specialist_tool_audit(
                    sequence,event_id,correlation_id,event_type,outcome,occurred_at,
                    payload_json,previous_hash,entry_hash
                ) VALUES(?,?,?,?,?,?,?,?,?)
            """, (sequence,event_id,correlation_id,event_type,outcome,timestamp,
                  payload_json,previous_hash,entry_hash))
        return {"sequence":sequence,"event_id":event_id,"correlation_id":correlation_id,
                "event_type":event_type,"outcome":outcome,"occurred_at":timestamp,
                "previous_hash":previous_hash,"entry_hash":entry_hash}

    def list_events(self, *, after_sequence: int = 0, limit: int = 100,
                    agent_id: str | None = None,
                    correlation_id: str | None = None) -> tuple[dict, ...]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence_invalid")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        if agent_id is not None and (
            not isinstance(agent_id, str) or
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id) is None
        ):
            raise ValueError("agent_id_invalid")
        if correlation_id is not None:
            try:
                parsed = uuid.UUID(correlation_id)
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError("correlation_id_invalid") from exc
            if str(parsed) != correlation_id:
                raise ValueError("correlation_id_invalid")
        clauses, values = ["sequence > ?"], [after_sequence]
        if correlation_id is not None:
            clauses.append("correlation_id = ?")
            values.append(correlation_id)
        if agent_id is not None:
            # Payloads are canonical JSON objects; JSON1 extracts the exact
            # agent_id field rather than performing a lossy substring match.
            clauses.append("json_extract(payload_json, '$.agent_id') = ?")
            values.append(agent_id)
        values.append(limit)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT sequence,event_id,correlation_id,event_type,outcome,occurred_at,"
                "payload_json,previous_hash,entry_hash FROM specialist_tool_audit WHERE "
                + " AND ".join(clauses) + " ORDER BY sequence ASC LIMIT ?", values,
            ).fetchall()
        return tuple({
            "sequence":row["sequence"],"event_id":row["event_id"],
            "correlation_id":row["correlation_id"],"event_type":row["event_type"],
            "outcome":row["outcome"],"occurred_at":row["occurred_at"],
            "payload":json.loads(row["payload_json"]),
            "previous_hash":row["previous_hash"],"entry_hash":row["entry_hash"],
        } for row in rows)

    def get_status(self) -> dict:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT COUNT(*) AS entries, COALESCE(MAX(sequence), 0) AS last_sequence "
                "FROM specialist_tool_audit"
            ).fetchone()
        entries = int(row["entries"])
        return {
            "entries": entries,
            "capacity": self.max_entries,
            "remaining": max(0, self.max_entries - entries),
            "capacity_reached": entries >= self.max_entries,
            "last_sequence": int(row["last_sequence"]),
        }

    def verify_integrity(self) -> dict:
        # Iterate the cursor rather than fetchall(): the configured ledger can
        # contain up to one million entries, so verification must stay bounded.
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT sequence,event_id,correlation_id,event_type,outcome,occurred_at,
                       payload_json,previous_hash,entry_hash
                FROM specialist_tool_audit ORDER BY sequence ASC
            """)
            previous = "0" * 64
            verified = 0
            for expected, row in enumerate(rows, start=1):
                if row["sequence"] != expected or row["previous_hash"] != previous:
                    return {"valid": False, "verified_entries": expected - 1,
                            "failed_sequence": row["sequence"], "reason": "chain_link_invalid"}
                try:
                    payload = json.loads(row["payload_json"])
                    if self._canonical(payload) != row["payload_json"]:
                        raise ValueError("noncanonical")
                    digest = self._entry_hash(
                        sequence=row["sequence"], event_id=row["event_id"],
                        correlation_id=row["correlation_id"], event_type=row["event_type"],
                        outcome=row["outcome"], occurred_at=row["occurred_at"],
                        payload_json=row["payload_json"], previous_hash=row["previous_hash"],
                    )
                except (TypeError, ValueError, json.JSONDecodeError, RecursionError):
                    return {"valid": False, "verified_entries": expected - 1,
                            "failed_sequence": row["sequence"], "reason": "entry_invalid"}
                if not _HASH.fullmatch(row["entry_hash"]) or row["entry_hash"] != digest:
                    return {"valid": False, "verified_entries": expected - 1,
                            "failed_sequence": row["sequence"], "reason": "entry_hash_invalid"}
                previous = row["entry_hash"]
                verified = expected
        return {"valid": True, "verified_entries": verified, "last_sequence": verified,
                "last_hash": previous}
